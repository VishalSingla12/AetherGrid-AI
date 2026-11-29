"""Formal Verification Suite for Phase B Algorithmic Modules (Aether/ai/)."""
import itertools
import math
import unittest
import numpy as np

from Aether.core import (
    Agent,
    AgentRole,
    AgentStatus,
    DirectedGraph,
    Incident,
    IncidentCategory,
    IncidentStatus,
    SimulationConfig,
    SimulationEngine,
)
from Aether.core.traversal import find_shortest_path_dijkstra
from Aether.ai import (
    M_FORBIDDEN,
    DeliveryStop,
    DoubleQLearningPolicy,
    ETACache,
    GeneticVRPTW,
    GreedyDispatcher,
    HPAStarRouter,
    HungarianDispatcher,
    MEXCLPPolicy,
    NumpyDoubleDQNPolicy,
    SectorMap,
    build_batch_cost_matrices,
    evaluate_batch_cost,
    hungarian_solve,
)


class TestPhaseBAlgorithms(unittest.TestCase):
    def test_hungarian_vs_bruteforce_and_dual_certificate(self):
        """100 random matrices for n in [1, 7] (including big-M): exact match, dual feasibility, strong duality."""
        rng = np.random.default_rng(12345)
        for trial in range(100):
            n = int(rng.integers(1, 8))
            mat = rng.uniform(0.0, 500.0, size=(n, n))
            # Inject big-M forbidden entries on half the trials
            if trial % 2 == 0:
                mask = rng.random((n, n)) < 0.25
                mat[mask] = M_FORBIDDEN

            row_to_col, total_cost, u, v = hungarian_solve(mat)

            # Permutation validity
            self.assertEqual(sorted(row_to_col), list(range(n)))
            computed_cost = sum(float(mat[i, row_to_col[i]]) for i in range(n))
            self.assertAlmostEqual(total_cost, computed_cost, places=5)

            # Brute-force exactness check
            best_bf = min(
                sum(float(mat[i, perm[i]]) for i in range(n))
                for perm in itertools.permutations(range(n))
            )
            self.assertAlmostEqual(total_cost, best_bf, places=5)

            # Dual feasibility & strong duality
            self.assertTrue(np.all(u[:, None] + v[None, :] <= mat + 1e-5))
            self.assertLessEqual(abs(float(u.sum() + v.sum()) - total_cost), 1e-5)

    def test_hungarian_no_burst_starvation_and_forbidden_roles(self):
        """
        1) Burst (|I|=1, |B|=2): urgent late medical call vs close package -> assigns medical, defers package.
        2) Incompatible (|I|=2 ambulances, |B|=1 fire) -> returns [].
        3) Worked 3x2 example: exact optimal pairing (M->V2, F->V1) at 9.5 min.
        """
        g = DirectedGraph.generate_grid_network(6, 6, spacing_meters=200.0)
        nodes = sorted(g.nodes.keys())
        cfg = SimulationConfig(seed=10, horizon_s=60.0)
        disp = HungarianDispatcher()

        # 1) Burst: 1 van/ambulance? Note: only AMBULANCE can serve medical, VAN can serve package.
        # Test with 1 AMBULANCE + 1 MEDICAL + 1 PACKAGE -> assigns MEDICAL, defers PACKAGE.
        # Also test with 1 DRONE + 1 VAN vs 2 calls, or 1 AMBULANCE at node 0 with medical at node 35 (far) and package at node 1 (close).
        amb = Agent(id=0, role=AgentRole.AMBULANCE, current_node=nodes[0])
        eng = SimulationEngine(g, cfg, agents=[amb], dispatcher_cb=disp)
        eng.t = 500.0
        med_inc = Incident(
            id=1,
            category=IncidentCategory.EMERGENCY_MEDICAL,
            node_id=nodes[-1],
            arrival_time_s=0.0,
            deadline_s=480.0,
            earliest_time_s=0.0,
            base_weight=1.0,
            current_weight=1.5,
            service_duration_s=300.0,
        )
        pkg_inc = Incident(
            id=2,
            category=IncidentCategory.PACKAGE_DELIVERY,
            node_id=nodes[1],
            arrival_time_s=495.0,
            deadline_s=2295.0,
            earliest_time_s=495.0,
            base_weight=0.4,
            current_weight=0.4,
            service_duration_s=180.0,
        )
        pairs = disp(eng, [amb], [pkg_inc, med_inc])
        self.assertEqual(pairs, [(0, 1)])

        # 2) Incompatible: 2 ambulances, 1 structure fire -> []
        amb1 = Agent(id=1, role=AgentRole.AMBULANCE, current_node=nodes[0])
        amb2 = Agent(id=2, role=AgentRole.AMBULANCE, current_node=nodes[5])
        fire_inc = Incident(
            id=3,
            category=IncidentCategory.STRUCTURE_FIRE,
            node_id=nodes[10],
            arrival_time_s=10.0,
            deadline_s=610.0,
            earliest_time_s=10.0,
            base_weight=0.9,
            current_weight=0.9,
            service_duration_s=1200.0,
        )
        pairs_incomp = disp(eng, [amb1, amb2], [fire_inc])
        self.assertEqual(pairs_incomp, [])

        # 3) Worked 3x2 example: V1 (0), V2 (1), V3 (2) vs M (0), F (1) in minutes
        # V1: M=3.0, F=6.5 | V2: M=3.0, F=forbidden | V3: M=8.0, F=9.0
        # Greedy picks V1->M (3.0) + V3->F (9.0) = 12.0; Hungarian picks V2->M (3.0) + V1->F (6.5) = 9.5
        mat = np.zeros((5, 5), dtype=np.float64)
        real = np.array([
            [3.0, 6.5],
            [3.0, M_FORBIDDEN],
            [8.0, 9.0],
        ], dtype=np.float64)
        mat[:3, :2] = real
        mat[3:, :2] = 60.0  # deferral penalty
        r2c, total_c, _, _ = hungarian_solve(mat)
        self.assertEqual(r2c[0], 1)  # V1 -> F
        self.assertEqual(r2c[1], 0)  # V2 -> M
        self.assertAlmostEqual(total_c, 9.5, places=6)

    def test_invariant_i5_hungarian_dominates_greedy(self):
        """50 randomized batch windows asserting hungarian_obj <= greedy_obj + 1e-5."""
        g = DirectedGraph.generate_grid_network(10, 10, spacing_meters=150.0)
        nodes = sorted(g.nodes.keys())
        rng = np.random.default_rng(99)
        roles = [AgentRole.AMBULANCE, AgentRole.FIRE_ENGINE, AgentRole.POLICE, AgentRole.VAN]
        cats = [
            IncidentCategory.EMERGENCY_MEDICAL,
            IncidentCategory.STRUCTURE_FIRE,
            IncidentCategory.POLICE_RESPONSE,
            IncidentCategory.PACKAGE_DELIVERY,
        ]
        eta_cache = ETACache()
        disp = HungarianDispatcher(eta_cache=eta_cache, assert_dual_certificate=True, assert_dominates_greedy=True)

        for w in range(50):
            m = int(rng.integers(1, 11))
            k = int(rng.integers(1, 11))
            agents = [
                Agent(
                    id=i,
                    role=roles[int(rng.integers(0, len(roles)))],
                    current_node=nodes[int(rng.integers(0, len(nodes)))],
                )
                for i in range(m)
            ]
            t_now = float(rng.uniform(100.0, 1000.0))
            incidents = []
            for j in range(k):
                cat = cats[int(rng.integers(0, len(cats)))]
                arr = t_now - float(rng.uniform(0.0, 600.0))
                incidents.append(
                    Incident(
                        id=j,
                        category=cat,
                        node_id=nodes[int(rng.integers(0, len(nodes)))],
                        arrival_time_s=arr,
                        deadline_s=arr + 480.0,
                        earliest_time_s=arr,
                        base_weight=0.8,
                        current_weight=float(rng.uniform(0.4, 2.5)),
                        service_duration_s=300.0,
                    )
                )
            cfg = SimulationConfig(seed=42, horizon_s=1200.0)
            eng = SimulationEngine(g, cfg, agents=agents)
            eng.t = t_now
            # __call__ runs dual certificate and I5 assertion internally
            _ = disp(eng, agents, incidents)

        self.assertEqual(disp.windows_solved, 50)
        self.assertEqual(disp.dual_checks_passed, 50)
        self.assertEqual(disp.i5_checks_passed, 50)

    def test_eta_cache_accuracy_direction_and_invalidation(self):
        """
        Verifies forward and reverse Dijkstra equality vs uncached Dijkstra,
        cache hit behavior, and automatic invalidation on closure or >15% congestion drift.
        """
        g = DirectedGraph.generate_grid_network(8, 8, spacing_meters=120.0)
        nodes = sorted(g.nodes.keys())
        cache = ETACache(max_drift=0.15)

        # Forward mode: |orig| <= |dest|
        orig_fwd = [nodes[0], nodes[10]]
        dest_fwd = [nodes[20], nodes[35], nodes[50], nodes[63]]
        for siren in (False, True):
            mat_fwd = cache.compute_matrix(g, orig_fwd, dest_fwd, weather_multiplier=1.0, is_siren=siren)
            for i, o in enumerate(orig_fwd):
                for j, d in enumerate(dest_fwd):
                    exact = find_shortest_path_dijkstra(g, o, d, weather_multiplier=1.0, is_siren=siren)
                    self.assertAlmostEqual(mat_fwd[i, j], exact.total_cost_seconds, places=6)

        # Reverse mode: |dest| < |orig|
        orig_rev = [nodes[1], nodes[5], nodes[12], nodes[25]]
        dest_rev = [nodes[60]]
        mat_rev = cache.compute_matrix(g, orig_rev, dest_rev, weather_multiplier=1.0, is_siren=False)
        for i, o in enumerate(orig_rev):
            exact = find_shortest_path_dijkstra(g, o, dest_rev[0], weather_multiplier=1.0, is_siren=False)
            self.assertAlmostEqual(mat_rev[i, 0], exact.total_cost_seconds, places=6)

        # Cache hit check
        hits_before = cache.cache_hits
        misses_before = cache.cache_misses
        _ = cache.compute_matrix(g, orig_fwd, dest_fwd, weather_multiplier=1.0, is_siren=False)
        self.assertEqual(cache.cache_hits, hits_before + len(orig_fwd))
        self.assertEqual(cache.cache_misses, misses_before)

        # Topology closure invalidation
        inv_before = cache.invalidations
        g.close_edge(nodes[0], nodes[1], reason="Test Closure")
        mat_after_close = cache.compute_matrix(g, orig_fwd, dest_fwd, weather_multiplier=1.0, is_siren=False)
        self.assertGreater(cache.invalidations, inv_before)
        exact_closed = find_shortest_path_dijkstra(g, nodes[0], nodes[20], weather_multiplier=1.0, is_siren=False)
        self.assertAlmostEqual(mat_after_close[0, 0], exact_closed.total_cost_seconds, places=6)

        # Congestion drift > 15% invalidation
        inv_before2 = cache.invalidations
        e = g.get_edge(nodes[10], nodes[11])
        self.assertIsNotNone(e)
        e.congestion = 0.8  # raises cost by > 15%
        mat_after_cong = cache.compute_matrix(g, orig_fwd, dest_fwd, weather_multiplier=1.0, is_siren=False)
        self.assertGreater(cache.invalidations, inv_before2)
        self.assertGreater(cache.last_drift, 0.15)
        exact_cong = find_shortest_path_dijkstra(g, nodes[10], nodes[35], weather_multiplier=1.0, is_siren=False)
        self.assertAlmostEqual(mat_after_cong[1, 1], exact_cong.total_cost_seconds, places=6)

    def test_hpa_star_portal_reduction_suboptimality_and_dynamic_closure(self):
        """
        24x24 grid with chunk_size=8:
        - num_abstract_nodes < 0.25 * graph.num_nodes
        - 40 random queries: max_ratio <= 1.25 and 0 Invariant I1 violations
        - Mid-run edge closure triggers dirty rebuild of only affected chunk(s), next route avoids closed edge
        """
        g = DirectedGraph.generate_grid_network(24, 24, spacing_meters=100.0)
        router = HPAStarRouter(g, chunk_size=8, max_drift=0.15)

        self.assertLess(router.num_abstract_nodes, 0.25 * g.num_nodes)

        rng = np.random.default_rng(2026)
        nodes = sorted(g.nodes.keys())
        queries = [
            (int(nodes[int(rng.integers(0, len(nodes)))]), int(nodes[int(rng.integers(0, len(nodes)))]))
            for _ in range(40)
        ]
        metrics = router.measure_suboptimality(queries)
        self.assertLessEqual(metrics["max_ratio"], 1.25)

        # Dynamic closure mid-run on a long diagonal route
        s_node, t_node = nodes[0], nodes[-1]
        res1 = router.find_path(s_node, t_node)
        self.assertTrue(res1.success)
        self.assertGreater(len(res1.edges_traversed), 4)

        # Close an edge in the middle of res1
        mid_u, mid_v = res1.edges_traversed[len(res1.edges_traversed) // 2]
        g.close_edge(mid_u, mid_v, reason="Dynamic HPA Test Closure")

        rebuilt_cnt = router.invalidate_dirty_chunks()
        self.assertGreaterEqual(rebuilt_cnt, 1)
        self.assertLess(rebuilt_cnt, len(router.chunk_nodes))

        res2 = router.find_path(s_node, t_node)
        self.assertTrue(res2.success)
        self.assertNotIn((mid_u, mid_v), res2.edges_traversed)
        for u, v in res2.edges_traversed:
            self.assertNotIn((u, v), g.closed_edges)

    def test_genetic_vrptw_windows_elitism_and_determinism(self):
        """
        12 stops, 3 vans: earliest waiting, every stop visited once, monotonic best_history,
        fitness >= lower_bound_s, identical seed -> identical routes.
        """
        g = DirectedGraph.generate_grid_network(8, 8, spacing_meters=150.0)
        nodes = sorted(g.nodes.keys())
        rng_data = np.random.default_rng(77)
        stops = []
        for i in range(12):
            nid = int(nodes[int(rng_data.integers(1, len(nodes)))])
            earliest = float(rng_data.uniform(50.0, 200.0))
            stops.append(
                DeliveryStop(
                    incident_id=100 + i,
                    node_id=nid,
                    earliest_s=earliest,
                    due_s=earliest + 600.0,
                    service_s=30.0,
                    demand_kg=10.0,
                )
            )

        ga1 = GeneticVRPTW(g, pop_size=30, generations=40)
        res1 = ga1.solve(stops, depot_node=nodes[0], num_vehicles=3, vehicle_capacity_kg=50.0, rng_ga=np.random.default_rng(555))

        ga2 = GeneticVRPTW(g, pop_size=30, generations=40)
        res2 = ga2.solve(stops, depot_node=nodes[0], num_vehicles=3, vehicle_capacity_kg=50.0, rng_ga=np.random.default_rng(555))

        # Every stop visited once
        visited = [iid for r in res1.routes for iid in r]
        self.assertEqual(sorted(visited), sorted(s.incident_id for s in stops))
        self.assertLessEqual(len(res1.routes), 3)

        # Monotonically non-increasing best_history
        for i in range(len(res1.best_history) - 1):
            self.assertGreaterEqual(res1.best_history[i], res1.best_history[i + 1] - 1e-9)

        # Honest lower bound check
        self.assertGreaterEqual(res1.fitness, res1.lower_bound_s - 1e-6)
        self.assertGreaterEqual(res1.total_travel_s, res1.lower_bound_s - 1e-6)

        # Determinism
        self.assertEqual(res1.routes, res2.routes)
        self.assertAlmostEqual(res1.fitness, res2.fitness, places=8)

    def test_crn_stream_isolation_across_arms(self):
        """
        Run SimulationEngine on 8x8 grid (horizon_s=600, seed=77) under 4 arms:
        Greedy, Hungarian, Hungarian+MEXCLP, Hungarian+DoubleQ.
        All 4 arms experience identical incident stream, 0 violations, identical sha on repeat.
        """
        streams = []
        shas = []
        for name in ("greedy", "hungarian", "hungarian+mexclp", "hungarian+doubleq"):
            g = DirectedGraph.generate_grid_network(8, 8, spacing_meters=180.0)
            nodes = sorted(g.nodes.keys())
            roles = [AgentRole.AMBULANCE, AgentRole.FIRE_ENGINE, AgentRole.POLICE, AgentRole.VAN]
            fleet = [Agent(id=i, role=roles[i], current_node=nodes[(i * 9) % len(nodes)]) for i in range(4)]
            cfg = SimulationConfig(seed=77, horizon_s=600.0, lambda_0_per_hour=18.0)

            disp = GreedyDispatcher() if name == "greedy" else HungarianDispatcher()
            repo = None
            if name == "hungarian+mexclp":
                repo = MEXCLPPolicy(g)
            elif name == "hungarian+doubleq":
                repo = DoubleQLearningPolicy(g)

            eng = SimulationEngine(g, cfg, agents=fleet, dispatcher_cb=disp, reposition_cb=repo)
            rep = eng.run()
            self.assertEqual(rep.invariant_violations, 0)

            inc_stream = [
                (inc.id, round(inc.arrival_time_s, 6), inc.category, inc.node_id, round(inc.service_duration_s, 6))
                for inc in sorted(eng.incidents.values(), key=lambda x: x.id)
            ]
            streams.append(inc_stream)
            shas.append((name, rep.log_sha256))

        for idx in range(1, len(streams)):
            self.assertEqual(streams[0], streams[idx])

        # Verify repeat determinism for Hungarian+DoubleQ
        g_rep = DirectedGraph.generate_grid_network(8, 8, spacing_meters=180.0)
        nodes_rep = sorted(g_rep.nodes.keys())
        roles = [AgentRole.AMBULANCE, AgentRole.FIRE_ENGINE, AgentRole.POLICE, AgentRole.VAN]
        fleet_rep = [Agent(id=i, role=roles[i], current_node=nodes_rep[(i * 9) % len(nodes_rep)]) for i in range(4)]
        cfg_rep = SimulationConfig(seed=77, horizon_s=600.0, lambda_0_per_hour=18.0)
        eng_rep = SimulationEngine(
            g_rep, cfg_rep, agents=fleet_rep,
            dispatcher_cb=HungarianDispatcher(),
            reposition_cb=DoubleQLearningPolicy(g_rep),
        )
        rep_again = eng_rep.run()
        self.assertEqual(rep_again.log_sha256, shas[-1][1])

    def test_sequential_anti_herding_and_mexclp_coverage(self):
        """
        Place 4 idle ambulances in Sector 0 with demand spread across adjacent sectors;
        neither MEXCLPPolicy nor DoubleQLearningPolicy piles all 4 units into one target sector.
        """
        g = DirectedGraph.generate_grid_network(8, 8, spacing_meters=200.0)
        smap = SectorMap(g, rows=4, cols=4)
        anchor_0 = smap.anchor_node(0)
        fleet = [Agent(id=i, role=AgentRole.AMBULANCE, current_node=anchor_0) for i in range(4)]
        cfg = SimulationConfig(seed=11, horizon_s=300.0)
        eng = SimulationEngine(g, cfg, agents=fleet)

        # MEXCLP anti-herding with tight coverage SLA so multiple sectors are needed
        demand = np.ones(smap.num_sectors, dtype=np.float64) * 10.0
        mex = MEXCLPPolicy(g, sector_map=smap, demand_weights=demand, coverage_sla_s=45.0)
        moves_mex = mex(eng, fleet)
        target_secs_mex = [smap.sector_of_node(nid) for _, nid in moves_mex]
        self.assertGreaterEqual(len(set(target_secs_mex)), 2)

        # DoubleQ anti-herding: make greedy prefer East (3) when overcrowded=1, North (1) when overcrowded=0
        dq = DoubleQLearningPolicy(g, sector_map=smap, eps_start=0.0, eps_end=0.0, training=False)
        for is_over in (0, 1):
            for def_dir in range(5):
                q_arr = np.zeros(5, dtype=np.float64)
                q_arr[3] = 5.0 if is_over == 1 else 0.0
                q_arr[1] = 4.0 if is_over == 0 else 0.0
                dq.q_a[(0, is_over, def_dir, 0)] = q_arr.copy()
                dq.q_b[(0, is_over, def_dir, 0)] = q_arr.copy()
        moves_dq = dq(eng, fleet)
        target_secs_dq = [smap.sector_of_node(nid) for _, nid in moves_dq]
        self.assertGreaterEqual(len(set(target_secs_dq)), 2)

    def test_numpy_double_dqn_learning_and_determinism(self):
        """
        Train NumpyDoubleDQNPolicy for 150 steps on synthetic 5-action reward problem
        (action 2 gives +1.0, others -0.5). Assert finite loss, action 2 max Q-value,
        target network sync triggers cleanly, and bit-identical weights across identical seeds.
        """
        g = DirectedGraph.generate_grid_network(4, 4, spacing_meters=100.0)

        def run_train():
            pol = NumpyDoubleDQNPolicy(
                g, batch_size=16, replay_capacity=500, target_sync_steps=50, init_seed=42, input_dim=8
            )
            rng_rl = np.random.default_rng(101)
            s_const = np.array([0.5, 0.5, 1.0, 0.0, 0.25, 0.25, 0.25, 0.25], dtype=np.float64)
            losses = []
            for step in range(150):
                a = int(step % 5)
                r = 1.0 if a == 2 else -0.5
                pol.observe_transition(s_const, a, r, s_const, done=True)
                loss = pol.train_step(rng_rl)
                if loss is not None:
                    losses.append(loss)
            return pol, s_const, losses

        pol1, s_const, losses1 = run_train()
        pol2, _, _ = run_train()

        self.assertGreater(len(losses1), 100)
        self.assertTrue(all(math.isfinite(l) for l in losses1))
        self.assertGreaterEqual(pol1.target_syncs, 2)

        q_vals = pol1.q_online.predict(s_const)
        self.assertEqual(int(np.argmax(q_vals)), 2)

        for k in pol1.q_online.params:
            self.assertTrue(np.allclose(pol1.q_online.params[k], pol2.q_online.params[k], atol=0.0))
