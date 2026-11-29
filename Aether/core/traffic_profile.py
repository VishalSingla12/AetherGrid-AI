"""Runtime Offline NYC Traffic & Collision Profile Loader (Stage 2)."""
import json
import math
import os
from typing import Any, Dict, List, Optional, Tuple
import numpy as np

from Aether.core.graph import DirectedGraph, TerrainType
from Aether.data.nyc_traffic_fetcher import build_fallback_manhattan_profile

_TERRAIN_BG_SCALE: Dict[TerrainType, float] = {
    TerrainType.HIGHWAY: 1.10,
    TerrainType.ARTERIAL: 1.00,
    TerrainType.URBAN: 0.90,
    TerrainType.ALLEY: 0.65,
    TerrainType.OFFROAD: 0.65,
}


class TrafficProfile:
    """
    Offline runtime representation of hourly sector background congestion,
    diurnal crash arrival multipliers, shifting spatial demand probabilities,
    and multi-unit collision stranding templates.
    """

    def __init__(self, data: Dict[str, Any]):
        self.raw = data
        self.schema: str = str(data.get("schema", "aeg-traffic-1"))
        self.source: str = str(data.get("source", "unknown"))
        self.bg_congestion: np.ndarray = np.asarray(data["bg_congestion"], dtype=np.float64)
        self.hourly_arrival_multiplier: np.ndarray = np.asarray(
            data["hourly_arrival_multiplier"], dtype=np.float64
        )
        self.hourly_sector_probs: np.ndarray = np.asarray(
            data["hourly_sector_probs"], dtype=np.float64
        )
        # Ensure rows are normalized probabilities
        row_sums = np.sum(self.hourly_sector_probs, axis=1, keepdims=True)
        row_sums = np.where(row_sums > 0.0, row_sums, 1.0)
        self.hourly_sector_probs = self.hourly_sector_probs / row_sums
        self.severe_collision_templates: List[Dict[str, Any]] = list(
            data.get("severe_collision_templates", [])
        )
        self.num_sectors: int = int(self.bg_congestion.shape[1])

    @classmethod
    def fallback_manhattan_prior(cls) -> "TrafficProfile":
        return cls(build_fallback_manhattan_profile())

    @classmethod
    def load(
        cls,
        path: str = "Aether/data/manhattan_traffic_profile.json",
        allow_fallback: bool = True,
    ) -> "TrafficProfile":
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return cls(json.load(f))
        if allow_fallback:
            return cls.fallback_manhattan_prior()
        raise FileNotFoundError(f"TrafficProfile cache not found at: {path}")

    def background_rho(self, sector_id: int, hour_of_day: float) -> float:
        hr = int(math.floor(hour_of_day)) % 24
        sec = max(0, min(self.num_sectors - 1, int(sector_id)))
        return float(np.clip(self.bg_congestion[hr, sec], 0.0, 0.90))

    def hourly_multiplier(self, hour_of_day: float) -> float:
        hr = int(math.floor(hour_of_day)) % 24
        return float(max(0.05, self.hourly_arrival_multiplier[hr]))

    def sector_demand_probs(self, hour_of_day: float) -> np.ndarray:
        hr = int(math.floor(hour_of_day)) % 24
        return self.hourly_sector_probs[hr].copy()

    def build_edge_bg_map(
        self,
        graph: DirectedGraph,
        node_to_sector: Dict[int, int],
        hour_of_day: float,
    ) -> Dict[Tuple[int, int], float]:
        """Maps sector bg_congestion to every directed edge scaled gently by terrain."""
        hr = int(math.floor(hour_of_day)) % 24
        bg_map: Dict[Tuple[int, int], float] = {}
        for edge in graph.get_all_edges():
            sec = node_to_sector.get(edge.u, 0)
            sec = max(0, min(self.num_sectors - 1, sec))
            base = float(self.bg_congestion[hr, sec])
            scale = _TERRAIN_BG_SCALE.get(edge.terrain, 0.90)
            bg_map[(edge.u, edge.v)] = float(np.clip(base * scale, 0.0, 0.90))
        return bg_map

    def sample_collision_events(
        self,
        graph: DirectedGraph,
        sector_nodes: Dict[int, List[int]],
        rng_arrivals: np.random.Generator,
        rng_marks: np.random.Generator,
        horizon_s: float,
        start_hour_of_day: float,
        rate_per_hour: float = 2.0,
    ) -> List[Dict[str, Any]]:
        """
        Generates deterministic multi-unit collision stranding events:
        (time_s, node_id, sector_id, street_name, hazard_duration_s, roles=['ambulance','police','fire_engine']).
        """
        if rate_per_hour <= 0.0 or horizon_s <= 0.0 or not graph.nodes:
            return []

        events: List[Dict[str, Any]] = []
        rate_per_s = float(rate_per_hour) / 3600.0
        t_curr = 0.0
        active_secs = [s for s, nids in sorted(sector_nodes.items()) if nids]
        all_nodes = sorted(graph.nodes.keys())

        while True:
            t_curr += float(rng_arrivals.exponential(1.0 / rate_per_s))
            if t_curr >= horizon_s:
                break
            hr_now = (start_hour_of_day + t_curr / 3600.0) % 24.0
            probs = self.sector_demand_probs(hr_now)

            # Restrict to non-empty sectors
            if active_secs:
                sec_probs = np.array([probs[s] for s in active_secs], dtype=np.float64)
                s_sum = float(np.sum(sec_probs))
                sec_probs = sec_probs / s_sum if s_sum > 0.0 else np.full(len(active_secs), 1.0 / len(active_secs))
                sec_id = int(active_secs[int(rng_marks.choice(len(active_secs), p=sec_probs))])
                cand_nodes = sorted(sector_nodes[sec_id])
            else:
                sec_id = 0
                cand_nodes = all_nodes

            nid = int(cand_nodes[int(rng_marks.integers(0, len(cand_nodes)))])
            street_name = "Manhattan Arterial"
            out_edges = graph.adj.get(nid, {})
            if out_edges:
                first_e = next(iter(out_edges.values()))
                if first_e.street_name:
                    street_name = first_e.street_name

            events.append({
                "time_s": round(t_curr, 6),
                "node_id": nid,
                "sector_id": sec_id,
                "street_name": street_name,
                "hazard_duration_s": 900.0,
                "roles": ["ambulance", "police", "fire_engine"],
            })

        return events
