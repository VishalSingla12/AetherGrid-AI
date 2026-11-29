"""Entrance-Portal Hierarchical Pathfinding A* (HPA*) with Dirty-Chunk Invalidation (Phase B)."""
from collections import defaultdict
import heapq
import math
import time
from typing import Dict, List, Optional, Set, Tuple
import numpy as np

from Aether.core.graph import DirectedGraph
from Aether.core.pricing import (
    CostModelParameters,
    calculate_edge_cost,
    compute_admissible_heuristic,
)
from Aether.core.traversal import RouteResult, find_shortest_path


class HPAStarRouter:
    """
    Hierarchical Pathfinding A* (Botea et al. 2004) with entrance-portal reduction
    and per-chunk dirty invalidation under dynamic closures, weather, and congestion drift.
    """

    def __init__(
        self,
        graph: DirectedGraph,
        chunk_size: int = 8,
        max_drift: float = 0.15,
        params: Optional[CostModelParameters] = None,
    ):
        self.graph = graph
        self.chunk_size = max(2, int(chunk_size))
        self.max_drift = float(max_drift)
        self.params = params or CostModelParameters()

        # Telemetry
        self.precompute_ms: float = 0.0
        self.dirty_rebuilds: int = 0
        self.num_abstract_nodes: int = 0
        self.num_abstract_edges: int = 0

        # Spatial chunk structures
        self.rows_c: int = 1
        self.cols_c: int = 1
        self.node_to_chunk: Dict[int, Tuple[int, int]] = {}
        self.chunk_nodes: Dict[Tuple[int, int], Set[int]] = defaultdict(set)

        # Portal & abstract graph structures
        self.chunk_portals: Dict[Tuple[int, int], Set[int]] = defaultdict(set)
        self.inter_chunk_arcs: Dict[int, List[Tuple[int, Tuple[int, int]]]] = defaultdict(list)
        # intra_dist[chunk][(p1, p2)] = cost
        self.intra_dist: Dict[Tuple[int, int], Dict[Tuple[int, int], float]] = defaultdict(dict)
        # intra_path[chunk][(p1, p2)] = [p1, ..., p2]
        self.intra_path: Dict[Tuple[int, int], Dict[Tuple[int, int], List[int]]] = defaultdict(dict)

        # Dirty-invalidation snapshots per chunk
        self._chunk_snapshot: Dict[
            Tuple[int, int], Tuple[int, float, bool, Dict[Tuple[int, int], Tuple[bool, bool, float]]]
        ] = {}
        self._last_global_topo_ver: int = -1
        self._last_weather_mult: float = 1.0
        self._last_is_siren: bool = False
        self._is_precomputed: bool = False

        self.precompute(weather_multiplier=1.0, is_siren=False)

    def _build_spatial_chunks(self) -> None:
        self.node_to_chunk.clear()
        self.chunk_nodes.clear()
        if not self.graph.nodes:
            return

        xs = [n.x for n in self.graph.nodes.values()]
        ys = [n.y for n in self.graph.nodes.values()]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        span_x = max(1e-6, max_x - min_x)
        span_y = max(1e-6, max_y - min_y)

        n_nodes = len(self.graph.nodes)
        bins = max(1, math.ceil(math.sqrt(n_nodes) / self.chunk_size))
        self.rows_c = bins
        self.cols_c = bins

        for nid in sorted(self.graph.nodes.keys()):
            node = self.graph.nodes[nid]
            cc = min(self.cols_c - 1, max(0, int((node.x - min_x) / span_x * self.cols_c)))
            cr = min(self.rows_c - 1, max(0, int((node.y - min_y) / span_y * self.rows_c)))
            chunk = (cr, cc)
            self.node_to_chunk[nid] = chunk
            self.chunk_nodes[chunk].add(nid)

    def _discover_entrance_portals(self) -> None:
        self.chunk_portals.clear()
        self.inter_chunk_arcs.clear()

        border_groups: Dict[Tuple[Tuple[int, int], Tuple[int, int]], List[Tuple[int, int]]] = defaultdict(list)
        for u in sorted(self.graph.adj.keys()):
            c1 = self.node_to_chunk[u]
            for v in sorted(self.graph.adj[u].keys()):
                c2 = self.node_to_chunk[v]
                if c1 != c2:
                    border_groups[(c1, c2)].append((u, v))

        for (c1, c2), edges in sorted(border_groups.items()):
            # Sort along border axis: horizontal neighbors vary in Y; vertical neighbors vary in X
            horizontal_border = (c1[0] == c2[0])
            if horizontal_border:
                edges_sorted = sorted(
                    edges,
                    key=lambda e: (self.graph.nodes[e[0]].y, e[0], e[1]),
                )
                coords = [self.graph.nodes[e[0]].y for e in edges_sorted]
            else:
                edges_sorted = sorted(
                    edges,
                    key=lambda e: (self.graph.nodes[e[0]].x, e[0], e[1]),
                )
                coords = [self.graph.nodes[e[0]].x for e in edges_sorted]

            # Estimate typical step to split into contiguous border segments
            diffs = [coords[i + 1] - coords[i] for i in range(len(coords) - 1) if coords[i + 1] - coords[i] > 1e-6]
            base_step = min(diffs) if diffs else 100.0
            gap_thresh = max(1e-3, 1.5 * base_step)

            segments: List[List[Tuple[int, int]]] = []
            curr_seg: List[Tuple[int, int]] = [edges_sorted[0]]
            for idx in range(1, len(edges_sorted)):
                prev_u, _ = edges_sorted[idx - 1]
                curr_u, _ = edges_sorted[idx]
                adjacent_in_graph = (
                    curr_u in self.graph.adj.get(prev_u, {})
                    or prev_u in self.graph.adj.get(curr_u, {})
                )
                if adjacent_in_graph or (coords[idx] - coords[idx - 1]) <= gap_thresh:
                    curr_seg.append(edges_sorted[idx])
                else:
                    segments.append(curr_seg)
                    curr_seg = [edges_sorted[idx]]
            segments.append(curr_seg)

            # Botea et al. (2004): 1 midpoint portal for < 6 edges; endpoints + midpoint (+ fastest) for >= 6 edges
            for seg in segments:
                if len(seg) < 6:
                    chosen = [seg[len(seg) // 2]]
                else:
                    cand_indices = sorted({0, len(seg) // 3, (2 * len(seg)) // 3, len(seg) - 1})
                    chosen = [seg[i] for i in cand_indices]
                    fastest = min(
                        seg,
                        key=lambda e: (self.graph.get_edge(e[0], e[1]).free_flow_time_seconds, e[0], e[1]),
                    )
                    if fastest not in chosen:
                        chosen.append(fastest)
                for u, v in chosen:
                    self.chunk_portals[c1].add(u)
                    self.chunk_portals[c2].add(v)
                    self.inter_chunk_arcs[u].append((v, c2))

    def _snapshot_chunk_edges(
        self,
        chunk: Tuple[int, int],
        weather_multiplier: float,
        is_siren: bool,
    ) -> Dict[Tuple[int, int], Tuple[bool, bool, float]]:
        snap: Dict[Tuple[int, int], Tuple[bool, bool, float]] = {}
        nodes_in_c = self.chunk_nodes.get(chunk, set())
        for u in nodes_in_c:
            for v, edge in self.graph.adj.get(u, {}).items():
                is_actually_open = edge.is_open and ((u, v) not in self.graph.closed_edges)
                c = (
                    calculate_edge_cost(
                        edge,
                        weather_multiplier=weather_multiplier,
                        params=self.params,
                        is_siren=is_siren,
                    )
                    if is_actually_open
                    else float("inf")
                )
                snap[(u, v)] = (is_actually_open, edge.is_hazard, c)
        return snap

    def _rebuild_chunk(
        self,
        chunk: Tuple[int, int],
        weather_multiplier: float,
        is_siren: bool,
    ) -> None:
        self.intra_dist[chunk].clear()
        self.intra_path[chunk].clear()
        nodes_in_c = self.chunk_nodes.get(chunk, set())
        portals = sorted(self.chunk_portals.get(chunk, set()))

        for p1 in portals:
            dist: Dict[int, float] = {p1: 0.0}
            parent: Dict[int, int] = {}
            pq: List[Tuple[float, int]] = [(0.0, p1)]
            while pq:
                d, u = heapq.heappop(pq)
                if d > dist.get(u, float("inf")):
                    continue
                for v, edge in self.graph.get_open_out_edges(u):
                    if v not in nodes_in_c:
                        continue
                    cost = calculate_edge_cost(
                        edge,
                        weather_multiplier=weather_multiplier,
                        params=self.params,
                        is_siren=is_siren,
                    )
                    nd = d + cost
                    if nd < dist.get(v, float("inf")):
                        dist[v] = nd
                        parent[v] = u
                        heapq.heappush(pq, (nd, v))

            for p2 in portals:
                if p2 == p1:
                    self.intra_dist[chunk][(p1, p2)] = 0.0
                    self.intra_path[chunk][(p1, p2)] = [p1]
                elif p2 in dist:
                    self.intra_dist[chunk][(p1, p2)] = dist[p2]
                    # Reconstruct concrete internal path
                    path = [p2]
                    curr = p2
                    while curr in parent:
                        curr = parent[curr]
                        path.append(curr)
                    path.reverse()
                    self.intra_path[chunk][(p1, p2)] = path

        snap = self._snapshot_chunk_edges(chunk, weather_multiplier, is_siren)
        self._chunk_snapshot[chunk] = (
            self.graph.topology_version,
            float(weather_multiplier),
            bool(is_siren),
            snap,
        )

    def _update_abstract_counts(self) -> None:
        abs_nodes = set()
        abs_edges = 0
        for c, portals in self.chunk_portals.items():
            abs_nodes.update(portals)
            abs_edges += len(self.intra_dist.get(c, {}))
        for u, arcs in self.inter_chunk_arcs.items():
            abs_edges += len(arcs)
        self.num_abstract_nodes = len(abs_nodes)
        self.num_abstract_edges = abs_edges

    def precompute(self, weather_multiplier: float = 1.0, is_siren: bool = False) -> float:
        t0 = time.perf_counter()
        self._build_spatial_chunks()
        self._discover_entrance_portals()
        for chunk in sorted(self.chunk_nodes.keys()):
            self._rebuild_chunk(chunk, weather_multiplier, is_siren)
        self._update_abstract_counts()
        self._last_global_topo_ver = self.graph.topology_version
        self._last_weather_mult = float(weather_multiplier)
        self._last_is_siren = bool(is_siren)
        self._is_precomputed = True
        self.precompute_ms = (time.perf_counter() - t0) * 1000.0
        return self.precompute_ms

    def invalidate_dirty_chunks(self, weather_multiplier: float = 1.0, is_siren: bool = False) -> int:
        """
        Checks every chunk for topology mutations, weather/siren mode shifts, or
        internal edge cost drift > max_drift. Rebuilds only affected dirty chunks.
        Returns number of chunks rebuilt.
        """
        if not self._is_precomputed:
            self.precompute(weather_multiplier, is_siren)
            return len(self.chunk_nodes)

        weather_changed = abs(float(weather_multiplier) - self._last_weather_mult) > 1e-6
        siren_changed = bool(is_siren) != self._last_is_siren
        topo_changed = self.graph.topology_version != self._last_global_topo_ver

        rebuilt = 0
        for chunk in sorted(self.chunk_nodes.keys()):
            is_dirty = weather_changed or siren_changed
            if not is_dirty:
                snap_entry = self._chunk_snapshot.get(chunk)
                if snap_entry is None:
                    is_dirty = True
                else:
                    _, _, _, old_snap = snap_entry
                    nodes_in_c = self.chunk_nodes[chunk]
                    for u in nodes_in_c:
                        for v, edge in self.graph.adj.get(u, {}).items():
                            is_actually_open = edge.is_open and ((u, v) not in self.graph.closed_edges)
                            old_info = old_snap.get((u, v))
                            if old_info is None:
                                is_dirty = True
                                break
                            old_open, old_haz, old_cost = old_info
                            if is_actually_open != old_open or edge.is_hazard != old_haz:
                                is_dirty = True
                                break
                            if is_actually_open:
                                c_now = calculate_edge_cost(
                                    edge,
                                    weather_multiplier=weather_multiplier,
                                    params=self.params,
                                    is_siren=is_siren,
                                )
                                if abs(c_now - old_cost) / max(1e-4, old_cost) > self.max_drift:
                                    is_dirty = True
                                    break
                        if is_dirty:
                            break

            if is_dirty:
                self._rebuild_chunk(chunk, weather_multiplier, is_siren)
                self.dirty_rebuilds += 1
                rebuilt += 1
            elif topo_changed:
                # Refresh chunk's recorded topology_version even if unchanged internally
                snap_entry = self._chunk_snapshot.get(chunk)
                if snap_entry is not None:
                    self._chunk_snapshot[chunk] = (
                        self.graph.topology_version,
                        snap_entry[1],
                        snap_entry[2],
                        snap_entry[3],
                    )

        if rebuilt > 0:
            self._update_abstract_counts()

        self._last_global_topo_ver = self.graph.topology_version
        self._last_weather_mult = float(weather_multiplier)
        self._last_is_siren = bool(is_siren)
        return rebuilt

    def _local_chunk_dijkstra(
        self,
        start_node: int,
        chunk: Tuple[int, int],
        targets: Set[int],
        weather_multiplier: float,
        is_siren: bool,
        reverse: bool = False,
    ) -> Tuple[Dict[int, float], Dict[int, List[int]], int]:
        nodes_in_c = self.chunk_nodes.get(chunk, set())
        dist: Dict[int, float] = {start_node: 0.0}
        parent: Dict[int, int] = {}
        pq: List[Tuple[float, int]] = [(0.0, start_node)]
        expanded = 0

        while pq:
            d, curr = heapq.heappop(pq)
            if d > dist.get(curr, float("inf")):
                continue
            expanded += 1
            if not reverse:
                neighbors = self.graph.get_open_out_edges(curr)
                for nxt, edge in neighbors:
                    if nxt not in nodes_in_c:
                        continue
                    cost = calculate_edge_cost(
                        edge, weather_multiplier=weather_multiplier, params=self.params, is_siren=is_siren
                    )
                    nd = d + cost
                    if nd < dist.get(nxt, float("inf")):
                        dist[nxt] = nd
                        parent[nxt] = curr
                        heapq.heappush(pq, (nd, nxt))
            else:
                rev_edges = self.graph.rev_adj.get(curr, {})
                for prev_u in sorted(rev_edges.keys()):
                    edge = rev_edges[prev_u]
                    if prev_u not in nodes_in_c:
                        continue
                    if not edge.is_open or (prev_u, curr) in self.graph.closed_edges:
                        continue
                    cost = calculate_edge_cost(
                        edge, weather_multiplier=weather_multiplier, params=self.params, is_siren=is_siren
                    )
                    nd = d + cost
                    if nd < dist.get(prev_u, float("inf")):
                        dist[prev_u] = nd
                        parent[prev_u] = curr
                        heapq.heappush(pq, (nd, prev_u))

        out_dists: Dict[int, float] = {}
        out_paths: Dict[int, List[int]] = {}
        for t in targets:
            if t in dist:
                out_dists[t] = dist[t]
                path = [t]
                curr = t
                while curr in parent:
                    curr = parent[curr]
                    path.append(curr)
                if not reverse:
                    path.reverse()
                # If reverse=True, path starts at t and ends at start_node (goal_id)
                out_paths[t] = path
        return out_dists, out_paths, expanded

    def find_path(
        self,
        start_id: int,
        goal_id: int,
        weather_multiplier: float = 1.0,
        is_siren: bool = False,
    ) -> RouteResult:
        t0 = time.perf_counter()
        if start_id not in self.graph.nodes or goal_id not in self.graph.nodes:
            return RouteResult(success=False, total_cost_seconds=float("inf"))
        if start_id == goal_id:
            return RouteResult(success=True, path=[start_id], total_cost_seconds=0.0)

        self.invalidate_dirty_chunks(weather_multiplier=weather_multiplier, is_siren=is_siren)

        c_start = self.node_to_chunk.get(start_id)
        c_goal = self.node_to_chunk.get(goal_id)
        if c_start is None or c_goal is None or c_start == c_goal or self.graph.num_nodes <= 64:
            return find_shortest_path(
                self.graph,
                start_id,
                goal_id,
                weather_multiplier=weather_multiplier,
                params=self.params,
                is_siren=is_siren,
            )

        start_portals = self.chunk_portals.get(c_start, set())
        goal_portals = self.chunk_portals.get(c_goal, set())
        if not start_portals or not goal_portals:
            return find_shortest_path(
                self.graph,
                start_id,
                goal_id,
                weather_multiplier=weather_multiplier,
                params=self.params,
                is_siren=is_siren,
            )

        s_dists, s_paths, exp_s = self._local_chunk_dijkstra(
            start_id, c_start, start_portals, weather_multiplier, is_siren, reverse=False
        )
        g_dists, g_paths, exp_g = self._local_chunk_dijkstra(
            goal_id, c_goal, goal_portals, weather_multiplier, is_siren, reverse=True
        )

        # Abstract A* from virtual START (-1) to virtual GOAL (-2)
        START_V = -1
        GOAL_V = -2
        goal_node_obj = self.graph.nodes[goal_id]
        max_speed = self.graph.max_network_speed

        g_score: Dict[int, float] = {START_V: 0.0}
        parent_abs: Dict[int, int] = {}
        visited_abs: Set[int] = set()
        pq: List[Tuple[float, int]] = [(0.0, START_V)]
        exp_abs = 0
        found = False

        while pq:
            f, curr = heapq.heappop(pq)
            if curr in visited_abs:
                continue
            visited_abs.add(curr)
            exp_abs += 1

            if curr == GOAL_V:
                found = True
                break

            g_curr = g_score[curr]
            if curr == START_V:
                for p in sorted(s_dists.keys()):
                    cost = s_dists[p]
                    ng = g_curr + cost
                    if ng < g_score.get(p, float("inf")):
                        g_score[p] = ng
                        parent_abs[p] = START_V
                        h = compute_admissible_heuristic(self.graph.nodes[p], goal_node_obj, max_speed)
                        heapq.heappush(pq, (ng + h, p))
            else:
                c_curr = self.node_to_chunk[curr]
                # 1. Intra-chunk edges to other portals in same chunk
                for p2 in sorted(self.chunk_portals.get(c_curr, set())):
                    if p2 == curr:
                        continue
                    cost_intra = self.intra_dist[c_curr].get((curr, p2))
                    if cost_intra is not None:
                        ng = g_curr + cost_intra
                        if ng < g_score.get(p2, float("inf")):
                            g_score[p2] = ng
                            parent_abs[p2] = curr
                            h = compute_admissible_heuristic(self.graph.nodes[p2], goal_node_obj, max_speed)
                            heapq.heappush(pq, (ng + h, p2))

                # 2. Inter-chunk edges to adjacent chunk portals
                for p_next, _ in self.inter_chunk_arcs.get(curr, []):
                    edge = self.graph.get_edge(curr, p_next)
                    if edge is None or not edge.is_open or (curr, p_next) in self.graph.closed_edges:
                        continue
                    cost_inter = calculate_edge_cost(
                        edge, weather_multiplier=weather_multiplier, params=self.params, is_siren=is_siren
                    )
                    ng = g_curr + cost_inter
                    if ng < g_score.get(p_next, float("inf")):
                        g_score[p_next] = ng
                        parent_abs[p_next] = curr
                        h = compute_admissible_heuristic(self.graph.nodes[p_next], goal_node_obj, max_speed)
                        heapq.heappush(pq, (ng + h, p_next))

                # 3. Direct to virtual GOAL if curr is a goal chunk portal reachable to goal_id
                if c_curr == c_goal and curr in g_dists:
                    ng = g_curr + g_dists[curr]
                    if ng < g_score.get(GOAL_V, float("inf")):
                        g_score[GOAL_V] = ng
                        parent_abs[GOAL_V] = curr
                        heapq.heappush(pq, (ng, GOAL_V))

        if not found:
            # Fallback to exact A* if portal-level connection is severed while non-portal path exists
            return find_shortest_path(
                self.graph,
                start_id,
                goal_id,
                weather_multiplier=weather_multiplier,
                params=self.params,
                is_siren=is_siren,
            )

        # Reconstruct abstract portal sequence
        abs_seq = []
        curr = GOAL_V
        while curr in parent_abs:
            curr = parent_abs[curr]
            if curr != START_V:
                abs_seq.append(curr)
        abs_seq.reverse()

        if not abs_seq:
            return find_shortest_path(
                self.graph, start_id, goal_id, weather_multiplier=weather_multiplier, params=self.params, is_siren=is_siren
            )

        # Stitch concrete path
        concrete_raw: List[int] = list(s_paths[abs_seq[0]])
        for i in range(len(abs_seq) - 1):
            p1, p2 = abs_seq[i], abs_seq[i + 1]
            c1, c2 = self.node_to_chunk[p1], self.node_to_chunk[p2]
            if c1 == c2:
                seg = self.intra_path[c1].get((p1, p2))
                if seg is None:
                    return find_shortest_path(
                        self.graph, start_id, goal_id, weather_multiplier=weather_multiplier, params=self.params, is_siren=is_siren
                    )
                concrete_raw.extend(seg)
            else:
                concrete_raw.extend([p1, p2])
        concrete_raw.extend(g_paths[abs_seq[-1]])

        # Deduplicate consecutive nodes
        concrete_path: List[int] = []
        for nid in concrete_raw:
            if not concrete_path or concrete_path[-1] != nid:
                concrete_path.append(nid)

        # Verify Invariant I1 and sum exact live edge costs
        total_cost = 0.0
        edge_costs: List[float] = []
        edges_traversed: List[Tuple[int, int]] = []
        streets: List[str] = []
        for i in range(len(concrete_path) - 1):
            u, v = concrete_path[i], concrete_path[i + 1]
            edge = self.graph.get_edge(u, v)
            if edge is None or not edge.is_open or (u, v) in self.graph.closed_edges:
                # Stale portal fallback
                return find_shortest_path(
                    self.graph, start_id, goal_id, weather_multiplier=weather_multiplier, params=self.params, is_siren=is_siren
                )
            assert (u, v) not in self.graph.closed_edges, f"Invariant I1 violation on {(u, v)}"
            c = calculate_edge_cost(
                edge, weather_multiplier=weather_multiplier, params=self.params, is_siren=is_siren
            )
            total_cost += c
            edge_costs.append(c)
            edges_traversed.append((u, v))
            streets.append(edge.street_name or "City Street")

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return RouteResult(
            success=True,
            path=concrete_path,
            total_cost_seconds=total_cost,
            nodes_expanded=exp_s + exp_g + exp_abs,
            frontier_peak_size=len(pq),
            cost_evaluations=len(edge_costs),
            search_time_ms=elapsed_ms,
            edge_costs=edge_costs,
            edges_traversed=edges_traversed,
            street_names=streets,
        )

    def measure_suboptimality(
        self,
        queries: List[Tuple[int, int]],
        weather_multiplier: float = 1.0,
    ) -> Dict[str, float]:
        """Returns {'mean_ratio', 'p95_ratio', 'max_ratio', 'mean_expansion_ratio'} vs exact A*."""
        ratios: List[float] = []
        exp_ratios: List[float] = []
        for s, g in queries:
            res_exact = find_shortest_path(
                self.graph, s, g, weather_multiplier=weather_multiplier, params=self.params
            )
            res_hpa = self.find_path(s, g, weather_multiplier=weather_multiplier)
            if res_exact.success and res_hpa.success and res_exact.total_cost_seconds > 0.0:
                ratios.append(res_hpa.total_cost_seconds / res_exact.total_cost_seconds)
                exp_ratios.append(res_hpa.nodes_expanded / max(1, res_exact.nodes_expanded))

        if not ratios:
            return {"mean_ratio": 1.0, "p95_ratio": 1.0, "max_ratio": 1.0, "mean_expansion_ratio": 1.0}

        return {
            "mean_ratio": float(np.mean(ratios)),
            "p95_ratio": float(np.percentile(ratios, 95)),
            "max_ratio": float(np.max(ratios)),
            "mean_expansion_ratio": float(np.mean(exp_ratios)),
        }
