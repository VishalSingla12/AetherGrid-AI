"""
Aether Corridor Closure & Invariant I1 Verification Test Suite
Verifies that:
1. Corridor block expansion captures all micro-segments between intersections.
2. Closing a corridor forces an immediate, deterministic detour with ZERO closed edge traversals (Invariant I1).
3. Reopening restores all edges and preserves original street names.
4. Severed network condition (destination unreachable) cleanly yields success=False without crashing.
"""

import unittest
from Aether.core.graph import DirectedGraph, TerrainType
from Aether.core.hazards import HazardManager
from Aether.core.traversal import (
    find_shortest_path,
    find_shortest_path_bidirectional,
    find_shortest_path_weighted,
    find_shortest_path_dijkstra,
)
from Aether.web.server import SimulationStateManager


class TestCorridorClosure(unittest.TestCase):
    """Verifies block-level corridor closure and Invariant I1 enforcement."""

    def setUp(self):
        """
        Constructs a grid with a multi-segmented corridor (Avenue) and a parallel detour (Boulevard).
        Nodes:
          0: Origin
          1 -> 2 -> 3: Micro-segments of "Main Avenue" (u=1 to 2, 2 to 3)
          4: Intersection / Destination
          5 -> 6 -> 7: Parallel "Detour Boulevard"
        """
        self.graph = DirectedGraph("CorridorCity")
        # Add nodes
        for nid, (x, y) in {
            0: (0.0, 0.0),
            1: (50.0, 0.0),
            2: (100.0, 0.0),
            3: (150.0, 0.0),
            4: (200.0, 0.0),
            5: (0.0, 100.0),
            6: (100.0, 100.0),
            7: (200.0, 100.0),
        }.items():
            self.graph.add_node(nid, x=x, y=y, lat=40.7 + y * 1e-4, lon=-74.0 + x * 1e-4)

        # Primary route: 0 -> 1 -> 2 -> 3 -> 4 ("Main Avenue", 4 segments)
        self.graph.add_edge(0, 1, length_meters=50.0, street_name="Cross Street", bidirectional=True)
        self.graph.add_edge(1, 2, length_meters=50.0, street_name="Main Avenue", bidirectional=True)
        self.graph.add_edge(2, 3, length_meters=50.0, street_name="Main Avenue", bidirectional=True)
        self.graph.add_edge(3, 4, length_meters=50.0, street_name="Main Avenue", bidirectional=True)

        # Detour route: 0 -> 5 -> 6 -> 7 -> 4 ("Detour Boulevard")
        self.graph.add_edge(0, 5, length_meters=100.0, street_name="Side Connector", bidirectional=True)
        self.graph.add_edge(5, 6, length_meters=100.0, street_name="Detour Boulevard", bidirectional=True)
        self.graph.add_edge(6, 7, length_meters=100.0, street_name="Detour Boulevard", bidirectional=True)
        self.graph.add_edge(7, 4, length_meters=100.0, street_name="Side Connector", bidirectional=True)

    def _create_manager(self):
        mgr = SimulationStateManager(default_map="grid16")
        mgr.graph = self.graph
        mgr.hazard_mgr = HazardManager(self.graph)
        return mgr

    def test_corridor_block_expansion(self):
        """Verify that selecting one micro-segment expands across the entire named block."""
        mgr = self._create_manager()

        # Query corridor block for micro-segment (2, 3)
        block = mgr.get_corridor_block(2, 3, max_meters=300.0)
        block_set = set(block)
        self.assertIn((2, 3), block_set)
        self.assertIn((3, 2), block_set)
        self.assertIn((1, 2), block_set)
        self.assertIn((2, 1), block_set)
        self.assertIn((3, 4), block_set)
        self.assertIn((4, 3), block_set)
        # Should NOT include Cross Street (0, 1) or Detour Boulevard (5, 6)
        self.assertNotIn((0, 1), block_set)
        self.assertNotIn((5, 6), block_set)

    def test_corridor_closure_detour_invariant_i1(self):
        """
        Verify that toggling closure on a micro-segment closes the corridor,
        forcing an immediate detour with strictly 0 closed edge traversals across all algorithms.
        """
        mgr = self._create_manager()

        # Baseline: initial route chooses Main Avenue (shorter: 200m vs 400m)
        r_init = find_shortest_path_bidirectional(mgr.graph, 0, 4)
        self.assertTrue(r_init.success)
        self.assertIn((1, 2), r_init.edges_traversed)

        # Toggle closure on single micro-segment (2, 3)
        res = mgr.toggle_closure(2, 3)
        self.assertTrue(res["success"])
        self.assertFalse(res["is_open"])
        self.assertGreaterEqual(res["active_closures_count"], 4)

        # Test all 4 algorithms under closure
        for name, algo_fn in [
            ("A*", find_shortest_path),
            ("Bidirectional A*", find_shortest_path_bidirectional),
            ("Weighted A*", lambda g, s, d: find_shortest_path_weighted(g, s, d, epsilon=2.0)),
            ("Dijkstra", find_shortest_path_dijkstra),
        ]:
            res_route = algo_fn(mgr.graph, 0, 4)
            self.assertTrue(res_route.success, f"{name} should find detour via Detour Boulevard")
            
            # INVARIANT I1: Zero closed edges traversed
            for u_seg, v_seg in res_route.edges_traversed:
                self.assertNotIn(
                    (u_seg, v_seg),
                    mgr.graph.closed_edges,
                    f"Invariant I1 Violation in {name}: traversed closed edge ({u_seg}, {v_seg})",
                )
            # Must take the detour route (0 -> 5 -> 6 -> 7 -> 4)
            self.assertIn((5, 6), res_route.edges_traversed)
            self.assertIn((6, 7), res_route.edges_traversed)

    def test_corridor_reopen_and_street_name_preservation(self):
        """Verify reopening restores edges and preserves street_name."""
        mgr = self._create_manager()

        # Close
        mgr.toggle_closure(2, 3)
        self.assertIn((2, 3), mgr.graph.closed_edges)

        # Reopen
        res = mgr.toggle_closure(2, 3)
        self.assertTrue(res["is_open"])
        self.assertEqual(len(mgr.graph.closed_edges), 0)

        # Verify street_name intact
        edge = mgr.graph.get_edge(2, 3)
        self.assertEqual(edge.street_name, "Main Avenue")
        self.assertTrue(edge.is_open)

    def test_severed_network_unreachable(self):
        """Verify that if both primary and detour routes are blocked, success=False is cleanly returned."""
        mgr = self._create_manager()

        # Close Main Avenue
        mgr.toggle_closure(2, 3)
        # Close Detour Boulevard
        mgr.toggle_closure(5, 6)

        # Both paths to Node 4 are now blocked
        r_bi = find_shortest_path_bidirectional(mgr.graph, 0, 4)
        self.assertFalse(r_bi.success)
        self.assertEqual(r_bi.total_cost_seconds, float("inf"))

        r_dijk = find_shortest_path_dijkstra(mgr.graph, 0, 4)
        self.assertFalse(r_dijk.success)


class TestHazMatExposureEvaluation(unittest.TestCase):
    """
    Verifies that hazardous materials exposure evaluation correctly clusters
    contiguous micro-segments into distinct incident sites and applies
    appropriate emergency PPE severity tiers.
    """

    def setUp(self):
        self.mgr = SimulationStateManager(default_map="grid16")

    def test_single_block_multisegment_spill_classified_as_level_1(self):
        """
        A single physical spill site spanning 9 micro-segments of Park Avenue South
        must be evaluated as 1 Incident Site (Level 1 Low Exposure, Level C PPE),
        NOT artificially inflated to Level 3 Critical Hot Zone.
        """
        g = DirectedGraph("HazMatTestCity")
        # Build 10 nodes (9 micro-segments of 10m each) along "Park Avenue South"
        for i in range(10):
            g.add_node(i, x=float(i * 10), y=0.0)
        edges = []
        for i in range(9):
            g.add_edge(i, i + 1, length_meters=10.0, street_name="Park Avenue South")
            edges.append((i, i + 1))
            # Mark all 9 micro-segments as hazardous
            edge = g.get_edge(i, i + 1)
            edge.is_hazard = True
            edge.hazard_penalty_seconds = 45.0

        self.mgr.graph = g
        res = self.mgr._evaluate_hazmat_exposure(edges)

        self.assertTrue(res["has_hazmat"])
        self.assertEqual(res["incident_sites_count"], 1)
        self.assertEqual(res["segments_count"], 9)
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["severity_code"], 1)
        self.assertEqual(res["severity_level"], "LEVEL 1 (LOW EXPOSURE)")
        self.assertIn("Level C PPE", res["ppe_gear"])
        self.assertIn("Park Avenue South", res["affected_streets"])
        self.assertIn("9 segments", res["crew_directive"])

    def test_multi_site_spill_classified_as_level_2(self):
        """
        Two distinct spill sites separated by a clean arterial road (> 50m)
        must be evaluated as 2 Incident Sites (Level 2 Elevated Toxicity, Level B SCBA).
        """
        g = DirectedGraph("HazMatMultiCity")
        # Site 1: nodes 0->1->2 (Park Ave S, 2 segments)
        # Clean road: nodes 2->3 (50m clean)
        # Site 2: nodes 3->4->5 (Broadway, 2 segments)
        for i in range(6):
            g.add_node(i, x=float(i * 30), y=0.0)

        g.add_edge(0, 1, length_meters=15.0, street_name="Park Avenue South")
        g.add_edge(1, 2, length_meters=15.0, street_name="Park Avenue South")
        g.add_edge(2, 3, length_meters=60.0, street_name="Clean Corridor")
        g.add_edge(3, 4, length_meters=15.0, street_name="Broadway")
        g.add_edge(4, 5, length_meters=15.0, street_name="Broadway")

        for u, v in [(0, 1), (1, 2), (3, 4), (4, 5)]:
            e = g.get_edge(u, v)
            e.is_hazard = True
            e.hazard_penalty_seconds = 45.0

        self.mgr.graph = g
        edges = [(0, 1), (1, 2), (2, 3), (3, 4), (4, 5)]
        res = self.mgr._evaluate_hazmat_exposure(edges)

        self.assertTrue(res["has_hazmat"])
        self.assertEqual(res["incident_sites_count"], 2)
        self.assertEqual(res["segments_count"], 4)
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["severity_code"], 2)
        self.assertEqual(res["severity_level"], "LEVEL 2 (ELEVATED TOXICITY)")
        self.assertIn("Level B PPE", res["ppe_gear"])
        self.assertIn("2 incident sites", res["crew_directive"])

    def test_four_distinct_sites_classified_as_level_3(self):
        """
        Four separate spill sites across town must escalate to Level 3 Critical Hot Zone (Level A PPE).
        """
        g = DirectedGraph("HazMatFourCity")
        # Pre-populate nodes 0 to 30
        for i in range(30):
            g.add_node(i, x=float(i * 20), y=0.0)

        # Build 4 separate sites with clean connectors in between
        edges = []
        curr = 0
        for site_idx in range(4):
            # 2 haz segments
            for _ in range(2):
                nxt = curr + 1
                g.add_edge(curr, nxt, length_meters=20.0, street_name=f"Avenue {site_idx}")
                e = g.get_edge(curr, nxt)
                e.is_hazard = True
                edges.append((curr, nxt))
                curr = nxt
            if site_idx < 3:
                # Clean connector of 80m
                nxt = curr + 1
                g.add_edge(curr, nxt, length_meters=80.0, street_name="Clean Buffer")
                edges.append((curr, nxt))
                curr = nxt

        self.mgr.graph = g
        res = self.mgr._evaluate_hazmat_exposure(edges)

        self.assertTrue(res["has_hazmat"])
        self.assertEqual(res["incident_sites_count"], 4)
        self.assertEqual(res["severity_code"], 3)
        self.assertEqual(res["severity_level"], "LEVEL 3 (CRITICAL BIOHAZARD HOT ZONE)")
        self.assertIn("Level A PPE", res["ppe_gear"])

    def test_bidirectional_exact_optimality_regression(self):
        """Regression test 1: Bidirectional A* exact equality vs Dijkstra."""
        import random
        # 1. 5-node tight highway graph
        g5 = DirectedGraph("Tight5")
        for i in range(5):
            g5.add_node(i, x=float(i * 100), y=0.0)
        g5.add_edge(0, 1, length_meters=100.0, terrain=TerrainType.HIGHWAY, bidirectional=True)
        g5.add_edge(1, 2, length_meters=100.0, terrain=TerrainType.HIGHWAY, bidirectional=True)
        g5.add_edge(2, 3, length_meters=100.0, terrain=TerrainType.HIGHWAY, bidirectional=True)
        g5.add_edge(3, 4, length_meters=100.0, terrain=TerrainType.HIGHWAY, bidirectional=True)
        # Detour with lower speed
        g5.add_edge(0, 2, length_meters=250.0, terrain=TerrainType.URBAN, bidirectional=True)
        g5.add_edge(2, 4, length_meters=250.0, terrain=TerrainType.URBAN, bidirectional=True)

        res_d = find_shortest_path_dijkstra(g5, 0, 4)
        res_bi = find_shortest_path_bidirectional(g5, 0, 4)
        self.assertTrue(res_d.success)
        self.assertTrue(res_bi.success)
        self.assertAlmostEqual(res_bi.total_cost_seconds, res_d.total_cost_seconds, places=5)
        self.assertEqual(res_bi.path, res_d.path)

        # 2. 100-query random highway grid
        grid = DirectedGraph.generate_grid_network(rows=8, cols=8, spacing_meters=100.0, highway_rows=[2, 5], highway_cols=[2, 5])
        rng = random.Random(42)
        node_ids = list(grid.nodes.keys())
        for _ in range(100):
            u = rng.choice(node_ids)
            v = rng.choice(node_ids)
            r_d = find_shortest_path_dijkstra(grid, u, v)
            r_bi = find_shortest_path_bidirectional(grid, u, v)
            self.assertEqual(r_d.success, r_bi.success)
            if r_d.success:
                self.assertAlmostEqual(r_bi.total_cost_seconds, r_d.total_cost_seconds, places=4)

    def test_pricing_weather_monotonicity_and_hazard_zero(self):
        """Regression test 2: pricing weather monotonicity and zero hazard penalty."""
        from Aether.core.pricing import calculate_edge_cost
        g = DirectedGraph("MonotonicCity")
        g.add_node(0, x=0.0, y=0.0)
        g.add_node(1, x=100.0, y=0.0)
        e_hwy = g.add_edge(0, 1, length_meters=100.0, terrain=TerrainType.HIGHWAY, street_name="Highway 1")

        cost_clear = calculate_edge_cost(e_hwy, weather_multiplier=1.0)
        cost_slight = calculate_edge_cost(e_hwy, weather_multiplier=1.10)
        cost_rain = calculate_edge_cost(e_hwy, weather_multiplier=1.22)
        cost_fog = calculate_edge_cost(e_hwy, weather_multiplier=1.45)

        # omega=1.10 must NOT jump to 1.85x Fog penalty
        self.assertLess(cost_slight, cost_fog)
        self.assertAlmostEqual(cost_slight, cost_clear * 1.10, places=4)

        # hazard_penalty_seconds=0.0 must add 0.0s, not default 45.0s
        e_hwy.is_hazard = True
        e_hwy.hazard_penalty_seconds = 0.0
        cost_zero_hazard = calculate_edge_cost(e_hwy, weather_multiplier=1.0)
        self.assertAlmostEqual(cost_zero_hazard, cost_clear, places=5)

    def test_corridor_block_stops_at_four_way_intersection(self):
        """Regression test 3: get_corridor_block() stops at 4-way named intersection."""
        g = DirectedGraph("Grid4Way")
        # Node 0 -(Main St)-> Node 1 -(Main St)-> Node 2
        # At Node 1, Cross St intersects: Node 3 -(Cross St)-> Node 1 -(Cross St)-> Node 4
        for i, (x, y) in enumerate([(0, 100), (100, 100), (200, 100), (100, 0), (100, 200)]):
            g.add_node(i, x=float(x), y=float(y))
        g.add_edge(0, 1, length_meters=100.0, street_name="Main Street", bidirectional=True)
        g.add_edge(1, 2, length_meters=100.0, street_name="Main Street", bidirectional=True)
        g.add_edge(3, 1, length_meters=100.0, street_name="Cross Street", bidirectional=True)
        g.add_edge(1, 4, length_meters=100.0, street_name="Cross Street", bidirectional=True)

        mgr = SimulationStateManager(default_map="grid16")
        mgr.graph = g
        mgr.hazard_mgr = HazardManager(g)

        # Clicking (0, 1) should include (0, 1) and (1, 0) but STOP at intersection Node 1 without including (1, 2)
        block = mgr.get_corridor_block(0, 1, max_meters=300.0)
        block_set = set(block)
        self.assertIn((0, 1), block_set)
        self.assertIn((1, 0), block_set)
        self.assertNotIn((1, 2), block_set)
        self.assertNotIn((2, 1), block_set)
        self.assertNotIn((3, 1), block_set)
        self.assertNotIn((1, 4), block_set)


if __name__ == "__main__":
    unittest.main()
