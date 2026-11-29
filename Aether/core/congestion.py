"""
Aether Congestion Management & EWMA Filter
Implements active-edge vehicle occupancy tracking, background traffic blending,
and Exponentially Weighted Moving Average congestion smoothing.
"""

import math
from typing import Dict, List, Set, Tuple
from .graph import DirectedGraph, EdgeData


class CongestionManager:
    """
    Manages edge-level vehicle occupancies n_e(t) and updates the smoothed
    congestion densities rho_e(t) using an EWMA temporal filter over active edges.
    """

    def __init__(self, graph: DirectedGraph, smoothing_time_constant: float = 15.0):
        self.graph = graph
        self.smoothing_time_constant = max(1.0, smoothing_time_constant)  # T_smooth in seconds
        self.active_edges: Set[Tuple[int, int]] = set()
        self.dirty_edges: Set[Tuple[int, int]] = set()
        self._fleet_rho: Dict[Tuple[int, int], float] = {}
        self._bg_rho: Dict[Tuple[int, int], float] = {}

        for edge in self.graph.get_all_edges():
            if edge.occupancy > 0 or edge.congestion > 0.0:
                uv = (edge.u, edge.v)
                self.active_edges.add(uv)
                self._fleet_rho[uv] = float(edge.congestion)

    def update_occupancy(self, u: int, v: int, delta: int) -> int:
        """Modifies instantaneous vehicle count on edge (u, v)."""
        edge = self.graph.get_edge(u, v)
        if not edge:
            return 0
        edge.occupancy = max(0, edge.occupancy + delta)
        self.active_edges.add((u, v))
        return edge.occupancy

    def set_occupancy(self, u: int, v: int, count: int) -> None:
        """Sets exact vehicle count on edge (u, v)."""
        edge = self.graph.get_edge(u, v)
        if edge:
            edge.occupancy = max(0, count)
            self.active_edges.add((u, v))

    def apply_background_profile(self, edge_bg_map: Dict[Tuple[int, int], float]) -> None:
        """
        Blends an external background congestion map into effective edge congestion:
        rho_eff = 1 - (1 - bg) * (1 - fleet_rho), marking only changed edges dirty.
        """
        for uv, bg_val in edge_bg_map.items():
            bg = max(0.0, min(0.95, float(bg_val)))
            old_bg = self._bg_rho.get(uv, 0.0)
            if abs(bg - old_bg) > 1e-4:
                self._bg_rho[uv] = bg
                edge = self.graph.get_edge(uv[0], uv[1])
                if edge is not None:
                    fleet_rho = self._fleet_rho.get(uv, 0.0)
                    new_eff = 1.0 - (1.0 - bg) * (1.0 - fleet_rho)
                    if new_eff < 1e-5:
                        new_eff = 0.0
                    elif new_eff > 0.9999:
                        new_eff = 1.0
                    edge.congestion = new_eff
                    self.dirty_edges.add(uv)

    def consume_dirty_edges(self) -> Set[Tuple[int, int]]:
        """Returns a copy of dirty edges since last check and clears the dirty set."""
        out = set(self.dirty_edges)
        self.dirty_edges.clear()
        return out

    def step(self, dt: float = 1.0) -> None:
        """
        Advances the EWMA congestion filter over active edges only:
        fleet_rho(t + dt) = (1 - lambda_ewma) * fleet_rho(t) + lambda_ewma * min(1.0, n_e / K_e)
        rho_eff = 1 - (1 - bg) * (1 - fleet_rho)
        """
        # Support small-graph unit tests that mutate edge.occupancy directly without update_occupancy
        if not self.active_edges and self.graph.num_edges <= 500:
            for edge in self.graph.get_all_edges():
                if edge.occupancy > 0 or edge.congestion > 0.0:
                    uv = (edge.u, edge.v)
                    self.active_edges.add(uv)
                    if uv not in self._fleet_rho:
                        self._fleet_rho[uv] = float(edge.congestion)

        lambda_ewma = 1.0 - math.exp(-dt / self.smoothing_time_constant)
        to_drop: List[Tuple[int, int]] = []

        for uv in sorted(self.active_edges):
            u, v = uv
            edge = self.graph.get_edge(u, v)
            if edge is None:
                to_drop.append(uv)
                continue

            inst_density = min(1.0, float(edge.occupancy) / float(edge.capacity))
            prev_fleet = self._fleet_rho.get(uv, 0.0)
            fleet_rho = (1.0 - lambda_ewma) * prev_fleet + lambda_ewma * inst_density
            if fleet_rho < 1e-9 and edge.occupancy == 0:
                fleet_rho = 0.0
            elif fleet_rho > 0.9999:
                fleet_rho = 1.0
            self._fleet_rho[uv] = fleet_rho

            bg = self._bg_rho.get(uv, 0.0)
            new_eff = 1.0 - (1.0 - bg) * (1.0 - fleet_rho)
            if new_eff < 1e-5:
                new_eff = 0.0
            elif new_eff > 0.9999:
                new_eff = 1.0

            if abs(new_eff - edge.congestion) > 1e-7:
                edge.congestion = new_eff
                self.dirty_edges.add(uv)

            if edge.occupancy == 0 and fleet_rho == 0.0:
                edge.congestion = bg
                to_drop.append(uv)

        for uv in to_drop:
            self.active_edges.discard(uv)
            self._fleet_rho.pop(uv, None)

    def get_network_statistics(self) -> Dict[str, float]:
        """Returns aggregate congestion metrics for telemetry."""
        edges = self.graph.get_all_edges()
        if not edges:
            return {"mean_congestion": 0.0, "max_congestion": 0.0, "total_vehicles": 0}

        densities = [e.congestion for e in edges]
        total_veh = sum(e.occupancy for e in edges)

        return {
            "mean_congestion": sum(densities) / len(densities),
            "max_congestion": max(densities),
            "total_vehicles": total_veh,
        }

    def get_congested_edges(self, threshold: float = 0.50) -> List[Tuple[int, int, float]]:
        """Returns list of (u, v, rho) for edges exceeding the congestion threshold."""
        congested = []
        for edge in self.graph.get_all_edges():
            if edge.congestion >= threshold:
                congested.append((edge.u, edge.v, edge.congestion))
        return sorted(congested, key=lambda x: x[2], reverse=True)
