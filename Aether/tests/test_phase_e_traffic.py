"""Automated Verification Suite for Hydrogen Stage (Performance, NYC Traffic Profile & RL v2)."""
import os
import tempfile
import unittest
import numpy as np

from Aether.ai import (
    ETACache,
    HungarianDispatcher,
    MEXCLPPolicy,
    SectorMap,
    StaticPostingPolicy,
    compute_role_coverage_potential,
)
from Aether.ai.repositioning import _DemandSupplyTracker
from Aether.core import Agent, AgentRole, DirectedGraph, SimulationConfig, SimulationEngine
from Aether.core.congestion import CongestionManager
from Aether.core.traffic_profile import TrafficProfile
from Aether.core.traversal import find_shortest_path_dijkstra
from Aether.verification import VerificationRunner


class TestPhaseETrafficAndPerf(unittest.TestCase):
    def test_static_posting_reset_episode_state_safe(self):
        """StaticPostingPolicy.reset_episode_state() executes cleanly without AttributeError."""
        g = DirectedGraph.generate_grid_network(6, 6, spacing_meters=150.0)
        pol = StaticPostingPolicy(g)
        pol.reset_episode_state()

    def test_active_edge_congestion_and_dirty_eta_cache_exact(self):
        """
        ETACache with CongestionManager dirty-edge checks matches uncached Dijkstra
        before/after congestion spikes (>15%) and closures while checking < 25% of edges.
        """
        g = DirectedGraph.generate_grid_network(12, 12, spacing_meters=150.0)
        cmgr = CongestionManager(g)
        cache = ETACache(max_drift=0.15, congestion_mgr=cmgr)
        nodes = sorted(g.nodes.keys())
        origs = [nodes[0], nodes[15]]
        dests = [nodes[70], nodes[120], nodes[-1]]

        # Initial compute (baseline snapshot)
        m0 = cache.compute_matrix(g, origs, dests, congestion_mgr=cmgr)
        for i, o in enumerate(origs):
            for j, d in enumerate(dests):
                ex = find_shortest_path_dijkstra(g, o, d)
                self.assertAlmostEqual(m0[i, j], ex.total_cost_seconds, places=6)

        # Sparse congestion spike on 2 edges -> step() marks only those dirty
        cmgr.set_occupancy(nodes[0], nodes[1], 100)
        cmgr.set_occupancy(nodes[1], nodes[2], 100)
        for _ in range(10):
            cmgr.step(dt=1.0)

        m1 = cache.compute_matrix(g, origs, dests, congestion_mgr=cmgr)
        self.assertLess(cache.last_edges_checked, 0.25 * g.num_edges)
        for i, o in enumerate(origs):
            for j, d in enumerate(dests):
                ex = find_shortest_path_dijkstra(g, o, d)
                self.assertAlmostEqual(m1[i, j], ex.total_cost_seconds, places=6)

        # Closure invalidation
        inv_prev = cache.invalidations
        g.close_edge(nodes[0], nodes[12], reason="Sparse Test Closure")
        m2 = cache.compute_matrix(g, origs, dests, congestion_mgr=cmgr)
        self.assertGreater(cache.invalidations, inv_prev)
        ex_closed = find_shortest_path_dijkstra(g, nodes[0], nodes[70])
        self.assertAlmostEqual(m2[0, 0], ex_closed.total_cost_seconds, places=6)

    def test_parallel_workers_bit_identical_to_serial(self):
        """ProcessPoolExecutor (max_workers=2) produces byte-identical SHA-256 and stats to max_workers=1."""
        with tempfile.TemporaryDirectory() as tmpdir:
            r_serial = VerificationRunner(
                scenario_name="smoke",
                test_seeds=[1, 2, 3],
                train_seeds=[1000, 1001],
                max_workers=1,
            ).run(output_path=os.path.join(tmpdir, "serial.json"))

            r_par = VerificationRunner(
                scenario_name="smoke",
                test_seeds=[1, 2, 3],
                train_seeds=[1000, 1001],
                max_workers=2,
            ).run(output_path=os.path.join(tmpdir, "parallel.json"))

        shas_s = [(r["seed"], r["arm"], r["log_sha256"]) for r in r_serial["records"]]
        shas_p = [(r["seed"], r["arm"], r["log_sha256"]) for r in r_par["records"]]
        self.assertEqual(shas_s, shas_p)
        self.assertAlmostEqual(
            r_serial["confirmatory_contrasts"]["H1"]["d_bar"],
            r_par["confirmatory_contrasts"]["H1"]["d_bar"],
            places=8,
        )

    def test_traffic_profile_blend_shift_and_collision_i1(self):
        """
        Loads TrafficProfile (live or fallback), asserts rho_eff in [0, 1],
        diurnal spatial demand shift, and 0 violations under collision clusters + hazards.
        """
        tp = TrafficProfile.load()
        self.assertFalse(np.allclose(tp.sector_demand_probs(8.0), tp.sector_demand_probs(20.0)))

        g = DirectedGraph.generate_grid_network(12, 12, spacing_meters=200.0)
        nodes = sorted(g.nodes.keys())
        fleet = [
            Agent(id=0, role=AgentRole.AMBULANCE, current_node=nodes[0]),
            Agent(id=1, role=AgentRole.AMBULANCE, current_node=nodes[20]),
            Agent(id=2, role=AgentRole.POLICE, current_node=nodes[40]),
            Agent(id=3, role=AgentRole.FIRE_ENGINE, current_node=nodes[60]),
            Agent(id=4, role=AgentRole.VAN, current_node=nodes[80]),
        ]
        cfg = SimulationConfig(
            seed=42,
            horizon_s=600.0,
            drain_after_horizon=True,
            lambda_0_per_hour=24.0,
            start_hour_of_day=7.0,
            traffic_profile=tp,
            collision_rate_per_hour=3.0,
        )
        eng = SimulationEngine(g, config=cfg, agents=fleet, dispatcher_cb=HungarianDispatcher())
        rep = eng.run()

        self.assertEqual(rep.invariant_violations, 0)
        self.assertEqual(rep.incidents_unserved, 0)
        for edge in g.get_all_edges():
            self.assertGreaterEqual(edge.congestion, 0.0)
            self.assertLessEqual(edge.congestion, 1.0)

    def test_rl_v2_energy_scale_and_role_aware_mexclp(self):
        """
        1) 60s relocation (~1.17 MJ) yields energy reward penalty inside [0.20, 0.60].
        2) Moving stranded idle ambulance from overcrowded low-demand sector to uncovered
           high-demand sector yields positive potential shaping Delta Phi > 0.
        3) Role-aware MEXCLP allocates ambulances to medical hotspots even when vans/police are parked there.
        """
        g = DirectedGraph.generate_grid_network(8, 8, spacing_meters=200.0)
        smap = SectorMap(g, rows=4, cols=4)

        # 1) Energy reward magnitude check
        tracker = _DemandSupplyTracker(smap)
        ag = Agent(id=0, role=AgentRole.AMBULANCE, current_node=smap.anchor_node(0))
        tracker.prev_energy_j[0] = 0.0
        ag.total_energy_consumed_j = 1.17e6  # ~60s relocation
        r_move = tracker.compute_agent_reward(ag, arrived_window=[], delta_phi=0.0)
        self.assertGreaterEqual(-r_move, 0.20)
        self.assertLessEqual(-r_move, 0.60)

        # 2) Potential shaping Delta Phi > 0 on unstranding
        demand = np.zeros(smap.num_sectors, dtype=np.float64)
        demand[0] = 0.01  # low-demand sector 0
        demand[15] = 0.80  # uncovered high-demand sector 15
        occ_before = np.zeros(smap.num_sectors, dtype=np.int64)
        occ_before[0] = 3  # overcrowded in low-demand sector 0
        occ_after = np.zeros(smap.num_sectors, dtype=np.int64)
        occ_after[0] = 2
        occ_after[15] = 1

        phi_before = compute_role_coverage_potential(smap, occ_before, demand)
        phi_after = compute_role_coverage_potential(smap, occ_after, demand)
        self.assertGreater(phi_after - phi_before, 0.0)

        # 3) Role-aware MEXCLP does not pool vans/police with ambulances
        hotspot_sec = 15
        hotspot_node = smap.anchor_node(hotspot_sec)
        other_node = smap.anchor_node(0)
        demand_mex = np.zeros(smap.num_sectors, dtype=np.float64)
        demand_mex[hotspot_sec] = 100.0
        demand_mex[0] = 1.0

        fleet = [
            Agent(id=0, role=AgentRole.VAN, current_node=hotspot_node),
            Agent(id=1, role=AgentRole.POLICE, current_node=hotspot_node),
            Agent(id=2, role=AgentRole.AMBULANCE, current_node=other_node),
        ]
        cfg = SimulationConfig(seed=7, horizon_s=300.0)
        eng = SimulationEngine(g, config=cfg, agents=fleet)
        mex = MEXCLPPolicy(g, sector_map=smap, demand_weights=demand_mex, coverage_sla_s=10.0)
        moves = mex(eng, fleet)
        moved_ids = {aid: smap.sector_of_node(nid) for aid, nid in moves}
        self.assertEqual(moved_ids.get(2), hotspot_sec)
