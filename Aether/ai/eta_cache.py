"""Direction-Adaptive, Class-Conditioned ETA Cache with Dirty-Edge Drift Checking (Phase B/E)."""
import heapq
import math
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
import numpy as np

from Aether.core.graph import DirectedGraph
from Aether.core.pricing import CostModelParameters, calculate_edge_cost


class ETACache:
    """
    Caches single-source shortest-path distance maps (forward or reverse Dijkstra)
    for two routing cost classes: civilian/logistics (is_siren=False) and emergency
    under siren (is_siren=True). Automatically invalidates when topology mutates,
    weather changes, or dirty/active-edge cost drift exceeds max_drift.
    """

    def __init__(
        self,
        max_drift: float = 0.15,
        params: Optional[CostModelParameters] = None,
        congestion_mgr: Optional[Any] = None,
    ):
        self.max_drift = float(max_drift)
        self.params = params or CostModelParameters()
        self.congestion_mgr = congestion_mgr

        # Telemetry
        self.cache_hits: int = 0
        self.cache_misses: int = 0
        self.invalidations: int = 0
        self.last_drift: float = 0.0
        self.last_edges_checked: int = 0

        # Internal state
        self._cache: Dict[Tuple[bool, str, int], Dict[int, float]] = {}
        self._cached_topology_version: Optional[int] = None
        self._cached_weather_mult: float = 1.0
        self._baseline_costs: Dict[Tuple[int, int], float] = {}
        self._baseline_rho: Dict[Tuple[int, int], float] = {}

    def _snapshot_baseline(
        self,
        graph: DirectedGraph,
        weather_multiplier: float,
        congestion_mgr: Optional[Any] = None,
    ) -> None:
        self._cached_topology_version = graph.topology_version
        self._cached_weather_mult = float(weather_multiplier)
        self._baseline_costs.clear()
        self._baseline_rho.clear()
        for u, out_dict in graph.adj.items():
            for v, edge in out_dict.items():
                if edge.is_open and (u, v) not in graph.closed_edges:
                    c = calculate_edge_cost(
                        edge,
                        weather_multiplier=weather_multiplier,
                        params=self.params,
                        is_siren=False,
                    )
                    self._baseline_costs[(u, v)] = c
                    self._baseline_rho[(u, v)] = float(edge.congestion)
        if congestion_mgr is not None:
            congestion_mgr.consume_dirty_edges()

    def check_and_invalidate(
        self,
        graph: DirectedGraph,
        weather_multiplier: float,
        congestion_mgr: Optional[Any] = None,
    ) -> bool:
        """
        Checks topology version, weather multiplier, and max dirty/active-edge cost drift.
        Flushes cache and updates baseline snapshot if stale.
        Returns True if an invalidation flush occurred.
        """
        cmgr = congestion_mgr if congestion_mgr is not None else self.congestion_mgr

        if self._cached_topology_version is None:
            self._snapshot_baseline(graph, weather_multiplier, cmgr)
            self.last_drift = 0.0
            self.last_edges_checked = len(self._baseline_costs)
            return False

        if (
            graph.topology_version != self._cached_topology_version
            or abs(float(weather_multiplier) - self._cached_weather_mult) > 1e-6
        ):
            self._cache.clear()
            self.invalidations += 1
            self.last_drift = 0.0
            self._snapshot_baseline(graph, weather_multiplier, cmgr)
            self.last_edges_checked = len(self._baseline_costs)
            return True

        if cmgr is not None:
            candidates: Iterable[Tuple[int, int]] = cmgr.consume_dirty_edges()
        else:
            cand_list: List[Tuple[int, int]] = []
            for u, out_dict in graph.adj.items():
                for v, edge in out_dict.items():
                    if not edge.is_open or (u, v) in graph.closed_edges:
                        continue
                    if edge.congestion > 0.0 or self._baseline_rho.get((u, v), 0.0) > 0.0:
                        cand_list.append((u, v))
            candidates = cand_list

        max_drift_val = 0.0
        checked = 0
        for u, v in candidates:
            edge = graph.get_edge(u, v)
            if edge is None or not edge.is_open or (u, v) in graph.closed_edges:
                continue
            checked += 1
            c_now = calculate_edge_cost(
                edge,
                weather_multiplier=weather_multiplier,
                params=self.params,
                is_siren=False,
            )
            c_base = self._baseline_costs.get((u, v))
            if c_base is None:
                max_drift_val = float("inf")
                break
            drift = abs(c_now - c_base) / max(1e-4, c_base)
            if drift > max_drift_val:
                max_drift_val = drift

        self.last_edges_checked = checked
        self.last_drift = max_drift_val
        if max_drift_val > self.max_drift:
            self._cache.clear()
            self.invalidations += 1
            self._snapshot_baseline(graph, weather_multiplier, cmgr)
            return True

        return False

    def _dijkstra_forward(
        self,
        graph: DirectedGraph,
        origin: int,
        weather_multiplier: float,
        is_siren: bool,
    ) -> Dict[int, float]:
        dist: Dict[int, float] = {origin: 0.0}
        if origin not in graph.nodes:
            return dist
        pq: List[Tuple[float, int]] = [(0.0, origin)]
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist.get(u, float("inf")):
                continue
            for v, edge in graph.get_open_out_edges(u):
                cost = calculate_edge_cost(
                    edge,
                    weather_multiplier=weather_multiplier,
                    params=self.params,
                    is_siren=is_siren,
                )
                nd = d + cost
                if nd < dist.get(v, float("inf")):
                    dist[v] = nd
                    heapq.heappush(pq, (nd, v))
        return dist

    def _dijkstra_reverse(
        self,
        graph: DirectedGraph,
        destination: int,
        weather_multiplier: float,
        is_siren: bool,
    ) -> Dict[int, float]:
        dist: Dict[int, float] = {destination: 0.0}
        if destination not in graph.nodes:
            return dist
        pq: List[Tuple[float, int]] = [(0.0, destination)]
        while pq:
            d, v = heapq.heappop(pq)
            if d > dist.get(v, float("inf")):
                continue
            rev_edges = graph.rev_adj.get(v, {})
            for u in sorted(rev_edges.keys()):
                edge = rev_edges[u]
                if not edge.is_open or (u, v) in graph.closed_edges:
                    continue
                cost = calculate_edge_cost(
                    edge,
                    weather_multiplier=weather_multiplier,
                    params=self.params,
                    is_siren=is_siren,
                )
                nd = d + cost
                if nd < dist.get(u, float("inf")):
                    dist[u] = nd
                    heapq.heappush(pq, (nd, u))
        return dist

    def compute_matrix(
        self,
        graph: DirectedGraph,
        origins: List[int],
        destinations: List[int],
        weather_multiplier: float = 1.0,
        is_siren: bool = False,
        congestion_mgr: Optional[Any] = None,
    ) -> np.ndarray:
        """
        Returns shape (len(origins), len(destinations)) float64 array in seconds
        (np.inf if unreachable). Automatically selects forward or reverse Dijkstra
        to minimize total shortest-path tree computations.
        """
        m = len(origins)
        n = len(destinations)
        mat = np.full((m, n), np.inf, dtype=np.float64)
        if m == 0 or n == 0:
            return mat

        self.check_and_invalidate(graph, weather_multiplier, congestion_mgr=congestion_mgr)

        uniq_orig = sorted(set(origins))
        uniq_dest = sorted(set(destinations))
        siren_flag = bool(is_siren)

        if len(uniq_orig) <= len(uniq_dest):
            trees: Dict[int, Dict[int, float]] = {}
            for o in uniq_orig:
                key = (siren_flag, "fwd", o)
                if key in self._cache:
                    self.cache_hits += 1
                    trees[o] = self._cache[key]
                else:
                    self.cache_misses += 1
                    d_map = self._dijkstra_forward(graph, o, weather_multiplier, siren_flag)
                    self._cache[key] = d_map
                    trees[o] = d_map

            for i, o in enumerate(origins):
                d_map = trees[o]
                for j, d in enumerate(destinations):
                    val = d_map.get(d)
                    if val is not None:
                        mat[i, j] = val
        else:
            trees_rev: Dict[int, Dict[int, float]] = {}
            for d in uniq_dest:
                key = (siren_flag, "rev", d)
                if key in self._cache:
                    self.cache_hits += 1
                    trees_rev[d] = self._cache[key]
                else:
                    self.cache_misses += 1
                    d_map = self._dijkstra_reverse(graph, d, weather_multiplier, siren_flag)
                    self._cache[key] = d_map
                    trees_rev[d] = d_map

            for j, d in enumerate(destinations):
                d_map = trees_rev[d]
                for i, o in enumerate(origins):
                    val = d_map.get(o)
                    if val is not None:
                        mat[i, j] = val

        return mat
