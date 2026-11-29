"""Automated Verification Suite for Phase C Mission Control Live Multi-Agent Layer."""
from http.server import ThreadingHTTPServer
import json
import threading
import unittest
import urllib.request

from Aether.ai import ETACache, HungarianDispatcher
from Aether.core import AgentStatus, DirectedGraph, SimulationConfig, SimulationEngine
from Aether.web import server as server_mod
from Aether.web.live_sim import LiveSimulationController, _build_default_fleet


class TestPhaseCMissionControlLive(unittest.TestCase):
    def test_live_controller_determinism_matches_headless(self):
        """Invariant I4: LiveSimulationController.step_ticks(300) matches headless SimulationEngine."""
        g1 = DirectedGraph.generate_grid_network(10, 10, spacing_meters=200.0)
        ctl = LiveSimulationController(g1, seed=99, strategy="hungarian", fleet_size=9, horizon_s=600.0, lambda_0_per_hour=24.0)
        kf = ctl.step_ticks(300)

        g2 = DirectedGraph.generate_grid_network(10, 10, spacing_meters=200.0)
        fleet2 = _build_default_fleet(g2, fleet_size=9)
        cfg2 = SimulationConfig(seed=99, horizon_s=600.0, lambda_0_per_hour=24.0)
        eng2 = SimulationEngine(g2, config=cfg2, agents=fleet2, dispatcher_cb=HungarianDispatcher(ETACache()))
        for _ in range(300):
            eng2.step()
        rep2 = eng2.generate_report()

        arrived2 = [inc for inc in eng2.incidents.values() if inc.arrival_at_scene_s is not None]
        expected_arrived_mean = (
            sum(inc.response_time_s for inc in arrived2 if inc.response_time_s is not None) / len(arrived2)
            if arrived2 else 0.0
        )
        self.assertEqual(kf["kpis"]["completed"], rep2.incidents_completed)
        self.assertAlmostEqual(kf["kpis"]["mean_response_s"], round(expected_arrived_mean, 2), places=2)
        self.assertEqual(kf["kpis"]["log_sha256"], rep2.log_sha256)

    def test_live_strategy_hot_swap_mid_run(self):
        """Hot-swap across all 4 strategies mid-run without resetting clock or fleet."""
        g = DirectedGraph.generate_grid_network(10, 10, spacing_meters=200.0)
        ctl = LiveSimulationController(g, seed=42, strategy="greedy", fleet_size=9, horizon_s=600.0)

        ctl.step_ticks(60)
        self.assertEqual(ctl.set_strategy("hungarian")["strategy"], "hungarian")
        ctl.step_ticks(60)
        self.assertEqual(ctl.set_strategy("hungarian_mexclp")["strategy"], "hungarian_mexclp")
        ctl.step_ticks(60)
        self.assertEqual(ctl.set_strategy("hungarian_doubleq")["strategy"], "hungarian_doubleq")
        kf = ctl.step_ticks(60)

        self.assertAlmostEqual(kf["sim_time_s"], 240.0, places=5)
        self.assertEqual(kf["strategy"], "hungarian_doubleq")
        self.assertEqual(kf["kpis"]["invariant_violations"], 0)
        self.assertEqual(len(kf["agents"]), 9)

    def test_live_mid_run_disruption_reroute_and_i1(self):
        """H3 + I1: Live edge closure forces 1-tick replanning avoiding the closed edge."""
        g = DirectedGraph.generate_grid_network(10, 10, spacing_meters=200.0)
        ctl = LiveSimulationController(g, seed=77, strategy="hungarian", fleet_size=9, horizon_s=1200.0, lambda_0_per_hour=36.0)

        target_agent = None
        close_uv = None
        for _ in range(300):
            ctl.step_ticks(1)
            for ag in ctl.engine.agents.values():
                if ag.status == AgentStatus.ENROUTE and ag.route:
                    rem = ag.route[ag.route_index :]
                    if len(rem) >= 3:
                        # Pick an upcoming edge after current active_edge
                        start_k = 1 if ag.active_edge is not None else 0
                        if start_k + 1 < len(rem):
                            u, v = rem[start_k], rem[start_k + 1]
                            if (u, v) not in g.closed_edges:
                                target_agent = ag
                                close_uv = (u, v)
                                break
            if target_agent is not None:
                break

        self.assertIsNotNone(target_agent, "Expected an ENROUTE agent with >=2 remaining edges")
        replans_before = ctl.engine.replans_count
        ctl.inject_closure(close_uv[0], close_uv[1], reason="Live Test Block")
        kf = ctl.step_ticks(1)

        self.assertGreater(ctl.engine.replans_count, replans_before)
        self.assertEqual(kf["kpis"]["invariant_violations"], 0)
        rem_after = target_agent.route[target_agent.route_index :]
        for k in range(len(rem_after) - 1):
            self.assertNotEqual((rem_after[k], rem_after[k + 1]), close_uv)

    def test_delta_diff_sequence_and_gap_resync(self):
        """Verifies monotonic seq, noop, delta changed_agents, and keyframe resync on gap."""
        g = DirectedGraph.generate_grid_network(10, 10, spacing_meters=200.0)
        ctl = LiveSimulationController(g, seed=42, strategy="hungarian", fleet_size=9, horizon_s=600.0)
        ctl.inject_rush_surge(extra_calls=4)
        s1 = ctl.seq
        ctl.step_ticks(15)
        s2 = ctl.seq
        self.assertGreater(s2, s1)

        noop = ctl.get_diff(s2)
        self.assertEqual(noop["type"], "noop")

        delta = ctl.get_diff(s1)
        self.assertEqual(delta["type"], "delta")
        self.assertEqual(delta["seq"], s2)
        self.assertIn("changed_agents", delta)
        self.assertGreater(len(delta["changed_agents"]), 0)

        kf_zero = ctl.get_diff(0)
        self.assertEqual(kf_zero["type"], "keyframe")

        # Overflow 30-frame history buffer to force gap resync
        for _ in range(35):
            ctl.step_ticks(1)
        kf_stale = ctl.get_diff(s1)
        self.assertEqual(kf_stale["type"], "keyframe")

    def test_inspector_agent_and_edge_telemetry(self):
        """Verifies inspect_entity for both agent and edge returns expected telemetry."""
        g = DirectedGraph.generate_grid_network(10, 10, spacing_meters=200.0)
        ctl = LiveSimulationController(g, seed=42, strategy="hungarian")

        ag_info = ctl.inspect_entity("agent", "0")
        self.assertTrue(ag_info["success"])
        self.assertGreater(ag_info["battery"], 0.0)
        self.assertIn("status", ag_info)

        edge_info = ctl.inspect_entity("edge", "0_1")
        self.assertTrue(edge_info["success"])
        self.assertGreater(edge_info["cost_s"], 0.0)
        self.assertGreaterEqual(edge_info["rho"], 0.0)
        self.assertGreater(edge_info["omega"], 0.0)

    def test_http_api_live_sim_end_to_end(self):
        """Spins up ThreadingHTTPServer on ephemeral port with grid16 and tests all /api/sim/* routes."""
        prev_state = server_mod.STATE
        server_mod.STATE = server_mod.SimulationStateManager(default_map="grid16")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server_mod.AetherHTTPRequestHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()

        def req_json(path: str, data=None):
            url = f"http://127.0.0.1:{port}{path}"
            if data is not None:
                body = json.dumps(data).encode("utf-8")
                r = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            else:
                r = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(r, timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                return json.loads(resp.read().decode("utf-8"))

        try:
            r_reset = req_json("/api/sim/reset", {"seed": 42, "strategy": "hungarian", "fleet_size": 9})
            self.assertEqual(r_reset["type"], "keyframe")

            r_step = req_json("/api/sim/step", {"ticks": 25})
            self.assertAlmostEqual(r_step["sim_time_s"], 25.0, places=4)

            r_strat = req_json("/api/sim/strategy", {"strategy": "hungarian_mexclp"})
            self.assertTrue(r_strat["success"])
            self.assertEqual(r_strat["strategy"], "hungarian_mexclp")

            r_state = req_json("/api/sim/state")
            self.assertEqual(r_state["strategy"], "hungarian_mexclp")
            self.assertEqual(r_state["kpis"]["invariant_violations"], 0)

            r_diff = req_json(f"/api/sim/diff?since_seq={r_reset['seq']}")
            self.assertIn(r_diff["type"], ("delta", "keyframe"))

            r_insp = req_json("/api/sim/inspect?kind=agent&id=0")
            self.assertTrue(r_insp["success"])
            self.assertEqual(r_insp["id"], 0)

            r_surge = req_json("/api/sim/disrupt", {"type": "rush_surge", "extra_calls": 3})
            self.assertTrue(r_surge["success"])
            self.assertEqual(len(r_surge["created_incident_ids"]), 3)

            r_bench = req_json("/api/sim/benchmark_compare", {"seeds": [1, 2], "horizon_s": 300.0})
            self.assertIn("strategies", r_bench)
            self.assertIn("hungarian", r_bench["strategies"])
            self.assertEqual(r_bench["strategies"]["hungarian"]["runs"][0]["invariant_violations"], 0)
        finally:
            server_mod.STATE.live_sim.stop()
            httpd.shutdown()
            httpd.server_close()
            server_mod.STATE = prev_state
