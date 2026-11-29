"""NHPP Incident Demand Generator, Incident Taxonomy and Priority Escalation (Phase A)."""
from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .graph import DirectedGraph
from .rng import DeterministicRNG


class IncidentCategory(Enum):
    EMERGENCY_MEDICAL = "emergency_medical"
    STRUCTURE_FIRE = "structure_fire"
    HAZMAT = "hazmat"
    POLICE_RESPONSE = "police_response"
    PACKAGE_DELIVERY = "package_delivery"


class IncidentStatus(Enum):
    BUFFERED = "buffered"
    ASSIGNED = "assigned"
    SERVICING = "servicing"
    COMPLETED = "completed"


@dataclass(frozen=True)
class CategoryParams:
    base_weight: float
    sla_seconds: float
    service_mean_s: float
    service_std_s: float
    prob: float


CATEGORY_SPEC: Dict[IncidentCategory, CategoryParams] = {
    IncidentCategory.EMERGENCY_MEDICAL: CategoryParams(
        base_weight=1.00, sla_seconds=480.0, service_mean_s=540.0, service_std_s=120.0, prob=0.35
    ),
    IncidentCategory.STRUCTURE_FIRE: CategoryParams(
        base_weight=0.90, sla_seconds=600.0, service_mean_s=1200.0, service_std_s=240.0, prob=0.10
    ),
    IncidentCategory.HAZMAT: CategoryParams(
        base_weight=0.95, sla_seconds=720.0, service_mean_s=1200.0, service_std_s=180.0, prob=0.05
    ),
    IncidentCategory.POLICE_RESPONSE: CategoryParams(
        base_weight=0.85, sla_seconds=600.0, service_mean_s=600.0, service_std_s=150.0, prob=0.15
    ),
    IncidentCategory.PACKAGE_DELIVERY: CategoryParams(
        base_weight=0.40, sla_seconds=1800.0, service_mean_s=180.0, service_std_s=45.0, prob=0.35
    ),
}

# (start_hour, end_hour, multiplier_of_lambda0) - exact 24 h piecewise-constant schedule (integral = 31.4 * lambda0)
DIURNAL_SCHEDULE: Tuple[Tuple[float, float, float], ...] = (
    (0.0, 6.0, 0.6),
    (6.0, 9.0, 2.4),
    (9.0, 12.0, 1.3),
    (12.0, 16.0, 1.0),
    (16.0, 19.0, 2.4),
    (19.0, 22.0, 1.3),
    (22.0, 24.0, 0.8),
)


@dataclass
class Incident:
    id: int
    category: IncidentCategory
    node_id: int
    arrival_time_s: float
    deadline_s: float               # arrival_time_s + sla_seconds
    earliest_time_s: float          # arrival_time_s (for VRPTW compatibility)
    base_weight: float
    current_weight: float
    service_duration_s: float
    status: IncidentStatus = IncidentStatus.BUFFERED
    assigned_agent_id: Optional[int] = None
    dispatch_time_s: Optional[float] = None
    arrival_at_scene_s: Optional[float] = None
    completion_time_s: Optional[float] = None
    path_trace: List[int] = field(default_factory=list)
    sla_met: Optional[bool] = None

    @property
    def response_time_s(self) -> Optional[float]:
        if self.arrival_at_scene_s is None:
            return None
        return self.arrival_at_scene_s - self.arrival_time_s

    def escalate(self, current_t: float, rate_per_min: float = 0.2, w_max: float = 3.0) -> None:
        if self.status in (IncidentStatus.BUFFERED, IncidentStatus.ASSIGNED):
            excess_min = max(0.0, current_t - self.deadline_s) / 60.0
            self.current_weight = min(w_max, self.base_weight + rate_per_min * excess_min)


class NHPPIncidentGenerator:
    """
    Generates non-homogeneous Poisson process (NHPP) incident arrivals using
    exact time-change inversion over the 24-hour diurnal intensity schedule.
    """

    def __init__(
        self,
        graph: DirectedGraph,
        rng: DeterministicRNG,
        lambda_0_per_hour: float = 18.0,
        start_hour_of_day: float = 7.0,
        uniform_floor: float = 0.25,
        hotspot_nodes: Optional[List[int]] = None,
        traffic_profile: Optional[Any] = None,
        sector_nodes: Optional[Dict[int, List[int]]] = None,
    ):
        self.graph = graph
        self.rng = rng
        self.lambda_0_per_hour = float(lambda_0_per_hour)
        self.start_hour_of_day = float(start_hour_of_day) % 24.0
        self.uniform_floor = float(uniform_floor)
        self.traffic_profile = traffic_profile
        self.sector_nodes = sector_nodes

        if hotspot_nodes is not None and len(hotspot_nodes) > 0:
            self.hotspot_nodes = list(hotspot_nodes)
        else:
            # Default to hospital/depot nodes or grid center
            preferred = [nid for nid, node in self.graph.nodes.items() if node.is_hospital or node.is_depot]
            if preferred:
                self.hotspot_nodes = preferred
            else:
                # Snap to center node
                xs = [n.x for n in self.graph.nodes.values()]
                ys = [n.y for n in self.graph.nodes.values()]
                cx = (min(xs) + max(xs)) / 2.0 if xs else 0.0
                cy = (min(ys) + max(ys)) / 2.0 if ys else 0.0
                best_n = min(self.graph.nodes.keys(), key=lambda nid: math.hypot(self.graph.nodes[nid].x - cx, self.graph.nodes[nid].y - cy))
                self.hotspot_nodes = [best_n]

        if self.traffic_profile is not None:
            self._schedule: Tuple[Tuple[float, float, float], ...] = tuple(
                (float(h), float(h + 1), self.traffic_profile.hourly_multiplier(h))
                for h in range(24)
            )
        else:
            self._schedule = DIURNAL_SCHEDULE

        self._daily_integral = sum(
            (end_h - start_h) * mult for start_h, end_h, mult in self._schedule
        ) * self.lambda_0_per_hour

    def _get_rate_at_hour(self, hour_of_day: float) -> float:
        """Returns rate in calls/second at given hour of day in [0, 24)."""
        h = hour_of_day % 24.0
        for start_h, end_h, mult in self._schedule:
            if start_h <= h < end_h:
                return (mult * self.lambda_0_per_hour) / 3600.0
        return (self._schedule[-1][2] * self.lambda_0_per_hour) / 3600.0

    def cumulative_intensity(self, t_s: float) -> float:
        """
        Exact closed-form cumulative intensity Lambda(t) = integral_0^t lambda(u) du.
        Unit: expected number of arrivals in [0, t_s].
        """
        if t_s <= 0.0:
            return 0.0

        full_days = int(t_s // 86400.0)
        rem_s = t_s % 86400.0
        total_lambda = full_days * self._daily_integral

        curr_h = self.start_hour_of_day
        rem_h = rem_s / 3600.0

        while rem_h > 1e-9:
            # Find current interval in self._schedule
            curr_h_mod = curr_h % 24.0
            active_segment = None
            for start_h, end_h, mult in self._schedule:
                if start_h <= curr_h_mod < end_h:
                    active_segment = (start_h, end_h, mult)
                    break
            if active_segment is None:
                active_segment = self._schedule[-1]

            _, end_h, mult = active_segment
            hours_left_in_seg = end_h - curr_h_mod
            dh = min(rem_h, hours_left_in_seg)
            total_lambda += mult * self.lambda_0_per_hour * dh
            curr_h = (curr_h + dh) % 24.0
            rem_h -= dh

        return total_lambda

    def invert_cumulative_intensity(self, target_s: float) -> float:
        """
        Inverts Lambda(t) = target_s using piecewise linear traversal.
        Guarantees Lambda(invert_cumulative_intensity(target_s)) == target_s.
        """
        if target_s <= 0.0:
            return 0.0

        full_days = int(target_s // self._daily_integral)
        rem_target = target_s % self._daily_integral
        t_accum_s = full_days * 86400.0

        curr_h = self.start_hour_of_day
        while rem_target > 1e-9:
            curr_h_mod = curr_h % 24.0
            active_segment = None
            for start_h, end_h, mult in self._schedule:
                if start_h <= curr_h_mod < end_h:
                    active_segment = (start_h, end_h, mult)
                    break
            if active_segment is None:
                active_segment = self._schedule[-1]

            _, end_h, mult = active_segment
            rate_per_sec = (mult * self.lambda_0_per_hour) / 3600.0
            hours_left_in_seg = end_h - curr_h_mod
            seg_capacity = rate_per_sec * (hours_left_in_seg * 3600.0)

            if rem_target <= seg_capacity:
                dt_s = rem_target / rate_per_sec
                t_accum_s += dt_s
                break
            else:
                rem_target -= seg_capacity
                t_accum_s += hours_left_in_seg * 3600.0
                curr_h = (curr_h + hours_left_in_seg) % 24.0

        return t_accum_s

    def generate_all(self, horizon_s: float) -> List[Incident]:
        """
        Generates all incident arrivals up to horizon_s using exact NHPP time-change inversion.
        Draws marks and service durations eagerly to satisfy Common Random Numbers (CRN).
        """
        arrivals_t: List[float] = []
        cum_s = 0.0

        # Step 1: Draw homogeneous Poisson process gaps E_i ~ Exp(1) and invert
        while True:
            gap = float(self.rng.arrivals.exponential(1.0))
            cum_s += gap
            t_arrival = self.invert_cumulative_intensity(cum_s)
            if t_arrival > horizon_s:
                break
            arrivals_t.append(t_arrival)

        # Precompute category arrays for rng.marks.choice
        cats = list(CATEGORY_SPEC.keys())
        cat_probs = [CATEGORY_SPEC[c].prob for c in cats]
        node_ids_sorted = sorted(self.graph.nodes.keys())
        num_nodes = len(node_ids_sorted)

        incidents: List[Incident] = []
        for idx, t_arr in enumerate(arrivals_t):
            # 1. Category draw from rng.marks
            cat = self.rng.marks.choice(cats, p=cat_probs)
            spec = CATEGORY_SPEC[cat]

            # 2. Node draw from rng.marks (traffic_profile sector shift or spatial mixture)
            if self.traffic_profile is not None and self.sector_nodes:
                hr_now = (self.start_hour_of_day + t_arr / 3600.0) % 24.0
                probs = self.traffic_profile.sector_demand_probs(hr_now)
                active_secs = [s for s, nids in sorted(self.sector_nodes.items()) if nids]
                if active_secs:
                    sec_probs = np.array([probs[s] for s in active_secs], dtype=np.float64)
                    s_sum = float(np.sum(sec_probs))
                    sec_probs = sec_probs / s_sum if s_sum > 0.0 else np.full(len(active_secs), 1.0 / len(active_secs))
                    sec_id = int(active_secs[int(self.rng.marks.choice(len(active_secs), p=sec_probs))])
                    cand_nodes = sorted(self.sector_nodes[sec_id])
                    node_id = int(cand_nodes[int(self.rng.marks.integers(0, len(cand_nodes)))])
                else:
                    node_id = node_ids_sorted[int(self.rng.marks.integers(0, num_nodes))]
            else:
                is_uniform = bool(self.rng.marks.uniform(0.0, 1.0) < self.uniform_floor)
                if is_uniform or not self.hotspot_nodes:
                    node_idx = int(self.rng.marks.integers(0, num_nodes))
                    node_id = node_ids_sorted[node_idx]
                else:
                    h_idx = int(self.rng.marks.integers(0, len(self.hotspot_nodes)))
                    hotspot_id = self.hotspot_nodes[h_idx]
                    h_node = self.graph.nodes[hotspot_id]
                    # Perturb around hotspot with Gaussian noise (std = 350m)
                    px = float(self.rng.marks.normal(h_node.x, 350.0))
                    py = float(self.rng.marks.normal(h_node.y, 350.0))
                    # Snap to closest node
                    node_id = min(self.graph.nodes.keys(), key=lambda nid: math.hypot(self.graph.nodes[nid].x - px, self.graph.nodes[nid].y - py))

            # 3. Lognormal service duration draw from rng.service
            m = spec.service_mean_s
            s = spec.service_std_s
            sigma_sq = math.log(1.0 + (s * s) / (m * m))
            mu = math.log(m) - sigma_sq / 2.0
            service_dur_s = float(self.rng.service.lognormal(mean=mu, sigma=math.sqrt(sigma_sq)))

            inc = Incident(
                id=idx,
                category=cat,
                node_id=node_id,
                arrival_time_s=t_arr,
                deadline_s=t_arr + spec.sla_seconds,
                earliest_time_s=t_arr,
                base_weight=spec.base_weight,
                current_weight=spec.base_weight,
                service_duration_s=service_dur_s,
            )
            incidents.append(inc)

        return incidents
