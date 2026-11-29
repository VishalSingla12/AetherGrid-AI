"""Spatial Sectors, Static Posting, MEXCLP, Double Q-Learning, and Pure-NumPy Double DQN (Phase B)."""
from collections import deque
from dataclasses import dataclass
import math
from typing import Deque, Dict, List, Optional, Tuple
import numpy as np

from Aether.core.agents import Agent, AgentRole, AgentStatus
from Aether.core.graph import DirectedGraph
from Aether.ai.eta_cache import ETACache

ACTIONS: Tuple[str, ...] = ("STAY", "N", "S", "E", "W")
ACTION_DELTAS: Tuple[Tuple[int, int], ...] = (
    (0, 0),   # STAY
    (1, 0),   # N (+row / +y)
    (-1, 0),  # S (-row / -y)
    (0, 1),   # E (+col / +x)
    (0, -1),  # W (-col / -x)
)


class SectorMap:
    """Divides graph bounding box into rows x cols spatial sectors with geometric anchor nodes."""

    def __init__(self, graph: DirectedGraph, rows: int = 4, cols: int = 4):
        self.graph = graph
        self.rows = max(1, int(rows))
        self.cols = max(1, int(cols))
        self.num_sectors = self.rows * self.cols

        self.node_to_sector: Dict[int, int] = {}
        self.sector_nodes: Dict[int, List[int]] = {s: [] for s in range(self.num_sectors)}
        self.sector_anchors: Dict[int, int] = {}
        self.active_sectors: List[int] = []

        self._build()

    def _build(self) -> None:
        if not self.graph.nodes:
            return
        xs = [n.x for n in self.graph.nodes.values()]
        ys = [n.y for n in self.graph.nodes.values()]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        span_x = max(1e-6, max_x - min_x)
        span_y = max(1e-6, max_y - min_y)

        for nid in sorted(self.graph.nodes.keys()):
            node = self.graph.nodes[nid]
            sc = min(self.cols - 1, max(0, int((node.x - min_x) / span_x * self.cols)))
            sr = min(self.rows - 1, max(0, int((node.y - min_y) / span_y * self.rows)))
            sec = sr * self.cols + sc
            self.node_to_sector[nid] = sec
            self.sector_nodes[sec].append(nid)

        for sec in range(self.num_sectors):
            nids = self.sector_nodes[sec]
            if not nids:
                continue
            cx = sum(self.graph.nodes[nid].x for nid in nids) / len(nids)
            cy = sum(self.graph.nodes[nid].y for nid in nids) / len(nids)
            anchor = min(
                nids,
                key=lambda nid: (
                    math.hypot(self.graph.nodes[nid].x - cx, self.graph.nodes[nid].y - cy),
                    nid,
                ),
            )
            self.sector_anchors[sec] = anchor
            self.active_sectors.append(sec)

    def sector_of_node(self, node_id: int) -> int:
        if node_id in self.node_to_sector:
            return self.node_to_sector[node_id]
        return self.active_sectors[0] if self.active_sectors else 0

    def anchor_node(self, sector_id: int) -> int:
        if sector_id in self.sector_anchors:
            return self.sector_anchors[sector_id]
        if self.active_sectors:
            return self.sector_anchors[self.active_sectors[0]]
        return next(iter(self.graph.nodes.keys()))

    def sector_coords(self, sector_id: int) -> Tuple[int, int]:
        return sector_id // self.cols, sector_id % self.cols

    def sector_center_norm(self, sector_id: int) -> Tuple[float, float]:
        sr, sc = self.sector_coords(sector_id)
        return (sc + 0.5) / self.cols, (sr + 0.5) / self.rows

    def step_sector(self, sector_id: int, action_idx: int) -> int:
        if action_idx <= 0 or action_idx >= len(ACTION_DELTAS):
            return sector_id
        sr, sc = self.sector_coords(sector_id)
        dr, dc = ACTION_DELTAS[action_idx]
        nr, nc = sr + dr, sc + dc
        if 0 <= nr < self.rows and 0 <= nc < self.cols:
            cand = nr * self.cols + nc
            if cand in self.sector_anchors:
                return cand
        return sector_id

    def valid_actions(self, sector_id: int) -> List[int]:
        valid = [0]
        for a_idx in range(1, len(ACTION_DELTAS)):
            if self.step_sector(sector_id, a_idx) != sector_id:
                valid.append(a_idx)
        return valid

    def sector_occupancy(self, agents: List[Agent]) -> np.ndarray:
        occ = np.zeros(self.num_sectors, dtype=np.int64)
        for ag in agents:
            if ag.status in (AgentStatus.IDLE, AgentStatus.RELOCATING):
                nid = ag.target_node if (ag.status == AgentStatus.RELOCATING and ag.target_node is not None) else ag.current_node
                sec = self.sector_of_node(nid)
                occ[sec] += 1
        return occ


class StaticPostingPolicy:
    """Assigns each agent a fixed home sector and returns idle agents outside their home sector."""

    def __init__(
        self,
        graph: DirectedGraph,
        sector_map: Optional[SectorMap] = None,
        home_posts: Optional[Dict[int, int]] = None,
    ):
        self.graph = graph
        self.sector_map = sector_map or SectorMap(graph)
        self.home_posts = dict(home_posts) if home_posts is not None else {}

    def reset_episode_state(self) -> None:
        """Stateless policy; nothing to reset between episodes."""
        pass

    def __call__(self, engine: "SimulationEngine", idle_agents: List[Agent]) -> List[Tuple[int, int]]:
        if not self.sector_map.active_sectors:
            return []
        moves: List[Tuple[int, int]] = []
        active = self.sector_map.active_sectors
        for ag in sorted(idle_agents, key=lambda a: a.id):
            home_sec = self.home_posts.get(ag.id, active[ag.id % len(active)])
            curr_sec = self.sector_map.sector_of_node(ag.current_node)
            if curr_sec != home_sec:
                moves.append((ag.id, self.sector_map.anchor_node(home_sec)))
        return moves


class MEXCLPPolicy:
    """
    Maximum Expected Covering Location Problem (Daskin 1983) EMS baseline.
    Greedily allocates target unit posts across sectors to maximize expected covered demand
    and sequentially dispatches surplus idle units to the nearest deficit sector anchor.
    """

    def __init__(
        self,
        graph: DirectedGraph,
        sector_map: Optional[SectorMap] = None,
        demand_weights: Optional[np.ndarray] = None,
        eta_cache: Optional[ETACache] = None,
        coverage_sla_s: float = 480.0,
        busy_fraction_q: float = 0.35,
        min_idle_s: float = 30.0,
    ):
        self.graph = graph
        self.sector_map = sector_map or SectorMap(graph)
        self.eta_cache = eta_cache or ETACache()
        self.coverage_sla_s = float(coverage_sla_s)
        self.busy_fraction_q = float(busy_fraction_q)
        self.min_idle_s = float(min_idle_s)
        self._last_profile_hour: int = -1

        n_sec = self.sector_map.num_sectors
        if demand_weights is not None:
            self.demand_weights = np.asarray(demand_weights, dtype=np.float64)
        else:
            self.demand_weights = np.array(
                [float(len(self.sector_map.sector_nodes[s])) for s in range(n_sec)],
                dtype=np.float64,
            )

        self._anchor_eta = np.full((n_sec, n_sec), np.inf, dtype=np.float64)
        self._coverage = np.zeros((n_sec, n_sec), dtype=bool)
        self._precompute_coverage()

    def _precompute_coverage(self) -> None:
        active = self.sector_map.active_sectors
        if not active:
            return
        anchors = [self.sector_map.anchor_node(s) for s in active]
        sub_eta = self.eta_cache.compute_matrix(self.graph, anchors, anchors, is_siren=True)
        for i, s1 in enumerate(active):
            for j, s2 in enumerate(active):
                t_val = float(sub_eta[i, j])
                self._anchor_eta[s1, s2] = t_val
                self._coverage[s2, s1] = (t_val <= self.coverage_sla_s)

    def compute_target_posts(
        self,
        num_units: int,
        busy_q: Optional[float] = None,
    ) -> Dict[int, int]:
        active = self.sector_map.active_sectors
        posts: Dict[int, int] = {s: 0 for s in active}
        if not active or num_units <= 0:
            return posts

        q = self.busy_fraction_q if busy_q is None else float(min(0.95, max(0.05, busy_q)))
        n_covered = np.zeros(self.sector_map.num_sectors, dtype=np.int64)

        for _ in range(num_units):
            best_s = active[0]
            best_gain = -1.0
            for s in active:
                covered_zones = self._coverage[:, s]
                gain = float(
                    np.sum(
                        self.demand_weights[covered_zones]
                        * (1.0 - q)
                        * (q ** n_covered[covered_zones])
                    )
                )
                if gain > best_gain + 1e-12:
                    best_gain = gain
                    best_s = s
            posts[best_s] += 1
            n_covered[self._coverage[:, best_s]] += 1

        return posts

    def update_demand_weights(self, weights: np.ndarray) -> None:
        self.demand_weights = np.asarray(weights, dtype=np.float64)

    def compute_target_posts_by_role(
        self,
        fleet_role_counts: Dict[AgentRole, int],
        busy_q: Optional[float] = None,
    ) -> Dict[AgentRole, Dict[int, int]]:
        out: Dict[AgentRole, Dict[int, int]] = {}
        for role in sorted(fleet_role_counts.keys(), key=lambda r: r.value):
            out[role] = self.compute_target_posts(fleet_role_counts[role], busy_q=busy_q)
        return out

    def reset_episode_state(self) -> None:
        """Clears episode-transient ETA cache without modifying demand_weights."""
        self.eta_cache._cache.clear()
        self.eta_cache._cached_topology_version = None
        self._last_profile_hour = -1

    def __call__(self, engine: "SimulationEngine", idle_agents: List[Agent]) -> List[Tuple[int, int]]:
        if not idle_agents or not self.sector_map.active_sectors:
            return []

        if getattr(engine, "traffic_profile", None) is not None:
            hr = int((engine.config.start_hour_of_day + engine.t / 3600.0) % 24.0)
            if hr != self._last_profile_hour:
                self._last_profile_hour = hr
                self.update_demand_weights(engine.traffic_profile.sector_demand_probs(float(hr)))

        all_agents = list(engine.agents.values())
        total_fleet = max(1, len(all_agents))
        busy_cnt = sum(
            1 for a in all_agents
            if a.status in (AgentStatus.ENROUTE, AgentStatus.SERVICING, AgentStatus.SEEKING_CHARGER, AgentStatus.RECHARGING)
        )
        q_live = min(0.95, max(0.05, busy_cnt / total_fleet))
        q_eff = 0.7 * self.busy_fraction_q + 0.3 * q_live

        relocating = [a for a in all_agents if a.status == AgentStatus.RELOCATING]
        pool = idle_agents + relocating

        # Group pool by AgentRole so incompatible vehicle types are never pooled
        pool_by_role: Dict[AgentRole, List[Agent]] = {}
        for a in pool:
            pool_by_role.setdefault(a.role, []).append(a)
        role_counts = {r: len(lst) for r, lst in pool_by_role.items()}
        target_by_role = self.compute_target_posts_by_role(role_counts, busy_q=q_eff)

        occ_by_role: Dict[AgentRole, np.ndarray] = {
            r: self.sector_map.sector_occupancy(lst)
            for r, lst in pool_by_role.items()
        }

        moves: List[Tuple[int, int]] = []
        for ag in sorted(idle_agents, key=lambda a: a.id):
            if ag.idle_since_t > 0.0 and (engine.t - ag.idle_since_t) < self.min_idle_s:
                continue
            r = ag.role
            occ = occ_by_role[r]
            target_posts = target_by_role[r]
            curr_sec = self.sector_map.sector_of_node(ag.current_node)
            if occ[curr_sec] <= target_posts.get(curr_sec, 0):
                continue

            deficits = [
                s for s in self.sector_map.active_sectors
                if occ[s] < target_posts.get(s, 0)
            ]
            if not deficits:
                continue

            best_target = min(
                deficits,
                key=lambda s: (float(self._anchor_eta[curr_sec, s]), s),
            )
            occ[curr_sec] -= 1
            occ[best_target] += 1
            moves.append((ag.id, self.sector_map.anchor_node(best_target)))

        return moves


def compute_role_coverage_potential(
    sector_map: SectorMap,
    same_role_occ: np.ndarray,
    demand_probs: np.ndarray,
    q: float = 0.35,
) -> float:
    """
    Potential-based unstranding shaping Phi_r(s) in [0, 1] minus overcrowding penalty.
    """
    if not sector_map.active_sectors:
        return 0.0
    d_arr = np.asarray(demand_probs, dtype=np.float64)
    d_sum = float(np.sum(d_arr))
    if d_sum <= 1e-12:
        d_norm = np.zeros(sector_map.num_sectors, dtype=np.float64)
        for s in sector_map.active_sectors:
            d_norm[s] = 1.0 / float(len(sector_map.active_sectors))
    else:
        d_norm = d_arr / d_sum

    covered_sum = 0.0
    overcrowded_units = 0
    total_units = max(1, int(np.sum(same_role_occ)))

    for z in sector_map.active_sectors:
        r_z, c_z = sector_map.sector_coords(z)
        cov_units = int(same_role_occ[z])
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nr, nc = r_z + dr, c_z + dc
            if 0 <= nr < sector_map.rows and 0 <= nc < sector_map.cols:
                nz = nr * sector_map.cols + nc
                if nz in sector_map.sector_anchors:
                    cov_units += int(same_role_occ[nz])
        covered_sum += float(d_norm[z]) * (1.0 - (q ** cov_units))

        u_z = int(same_role_occ[z])
        if u_z >= 2 or (float(d_norm[z]) < 0.04 and u_z >= 1):
            overcrowded_units += u_z

    frac_overcrowded = float(overcrowded_units) / float(total_units)
    return float(covered_sum - 0.15 * frac_overcrowded)


class _DemandSupplyTracker:
    """RL v2 per-agent local credit, potential shaping, and 1.0 MJ energy tracker."""

    def __init__(
        self,
        sector_map: SectorMap,
        t_ref: float = 480.0,
        e_move_ref: float = 1.0e6,
        w_resp: float = 1.0,
        w_sla: float = 0.6,
        w_cov: float = 1.2,
        w_energy: float = 0.35,
    ):
        self.sector_map = sector_map
        self.t_ref = float(t_ref)
        self.e_move_ref = float(e_move_ref)
        self.w_resp = float(w_resp)
        self.w_sla = float(w_sla)
        self.w_cov = float(w_cov)
        self.w_energy = float(w_energy)

        self.last_rl_t: float = -1e9
        self.prev_energy_j: Dict[int, float] = {}
        self.prev_phi_by_role: Dict[AgentRole, float] = {}
        self.recent_demand = np.zeros(sector_map.num_sectors, dtype=np.float64)
        self.empirical_demand: Optional[np.ndarray] = None

    def reset(self) -> None:
        self.last_rl_t = -1e9
        self.prev_energy_j.clear()
        self.prev_phi_by_role.clear()
        self.recent_demand.fill(0.0)

    def get_demand_probs(self, engine: "SimulationEngine") -> np.ndarray:
        if getattr(engine, "traffic_profile", None) is not None:
            hr_next = (engine.config.start_hour_of_day + (engine.t + 1800.0) / 3600.0) % 24.0
            return engine.traffic_profile.sector_demand_probs(hr_next)
        if self.empirical_demand is not None:
            return self.empirical_demand
        tot = float(np.sum(self.recent_demand))
        if tot > 1e-9:
            return self.recent_demand / tot
        probs = np.zeros(self.sector_map.num_sectors, dtype=np.float64)
        for s in self.sector_map.active_sectors:
            probs[s] = 1.0 / float(max(1, len(self.sector_map.active_sectors)))
        return probs

    def update_demand_and_collect_events(
        self, engine: "SimulationEngine"
    ) -> Tuple[List[Any], float, np.ndarray]:
        self.recent_demand *= 0.85
        t_now = float(engine.t)
        prev_t = self.last_rl_t

        arrived_window = []
        for inc in engine.incidents.values():
            if prev_t < inc.arrival_time_s <= t_now:
                sec = self.sector_map.sector_of_node(inc.node_id)
                self.recent_demand[sec] += inc.base_weight
            if inc.arrival_at_scene_s is not None and prev_t < inc.arrival_at_scene_s <= t_now:
                arrived_window.append(inc)

        self.last_rl_t = t_now
        return arrived_window, prev_t, self.get_demand_probs(engine)

    def compute_agent_reward(
        self,
        agent: Agent,
        arrived_window: List[Any],
        delta_phi: float,
    ) -> float:
        ag_sec = self.sector_map.sector_of_node(agent.current_node)
        resp_pen = 0.0
        sla_bon = 0.0
        for inc in arrived_window:
            credit = 0.0
            if inc.assigned_agent_id == agent.id:
                credit = 1.0
            elif self.sector_map.sector_of_node(inc.node_id) == ag_sec:
                credit = 0.25
            if credit > 0.0:
                rt = (inc.arrival_at_scene_s - inc.arrival_time_s) if inc.arrival_at_scene_s is not None else 0.0
                resp_pen += credit * inc.current_weight * (rt / self.t_ref)
                if inc.sla_met:
                    sla_bon += credit

        prev_e = self.prev_energy_j.get(agent.id, 0.0)
        delta_e = max(0.0, agent.total_energy_consumed_j - prev_e)
        self.prev_energy_j[agent.id] = agent.total_energy_consumed_j

        r = (
            -self.w_resp * resp_pen
            + self.w_sla * sla_bon
            + self.w_cov * delta_phi
            - self.w_energy * (delta_e / max(1.0, self.e_move_ref))
        )
        return float(np.clip(r, -10.0, 10.0))


def _direction_to_highest_uncovered_demand(
    sector_map: SectorMap,
    from_sec: int,
    same_role_occ: np.ndarray,
    demand_probs: np.ndarray,
    q: float = 0.35,
) -> int:
    if not sector_map.active_sectors:
        return 0
    scores = np.zeros(sector_map.num_sectors, dtype=np.float64)
    for z in sector_map.active_sectors:
        r_z, c_z = sector_map.sector_coords(z)
        cov = int(same_role_occ[z])
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nr, nc = r_z + dr, c_z + dc
            if 0 <= nr < sector_map.rows and 0 <= nc < sector_map.cols:
                nz = nr * sector_map.cols + nc
                if nz in sector_map.sector_anchors:
                    cov += int(same_role_occ[nz])
        scores[z] = float(demand_probs[z]) * (q ** cov)

    target_sec = max(sector_map.active_sectors, key=lambda s: (float(scores[s]), -s))
    if target_sec == from_sec or scores[target_sec] <= 1e-6:
        return 0
    r0, c0 = sector_map.sector_coords(from_sec)
    r1, c1 = sector_map.sector_coords(target_sec)
    dr = r1 - r0
    dc = c1 - c0
    if abs(dr) >= abs(dc):
        cand = 1 if dr > 0 else 2
    else:
        cand = 3 if dc > 0 else 4
    return cand if sector_map.step_sector(from_sec, cand) != from_sec else 0


class DoubleQLearningPolicy:
    """
    Sequential Tabular Double Q-Learning Repositioning Policy with CRN-isolated
    rng.rl draws, anti-herding projected occupancy updates, and MEXCLP fallback guard.
    """

    def __init__(
        self,
        graph: DirectedGraph,
        sector_map: Optional[SectorMap] = None,
        gamma: float = 0.97,
        eta: float = 0.12,
        eps_start: float = 1.0,
        eps_end: float = 0.05,
        eps_decay_steps: int = 200_000,
        decay_lr: bool = False,
        training: bool = True,
        min_idle_s: float = 30.0,
        empirical_demand: Optional[np.ndarray] = None,
    ):
        self.graph = graph
        self.sector_map = sector_map or SectorMap(graph)
        self.gamma = float(gamma)
        self.eta = float(eta)
        self.epsilon = float(eps_start)
        self.eps_start = float(eps_start)
        self.eps_end = float(eps_end)
        self.eps_decay_steps = max(1, int(eps_decay_steps))
        self.decay_lr = bool(decay_lr)
        self.training = bool(training)
        self.min_idle_s = float(min_idle_s)

        self.q_a: Dict[Tuple[int, int, int, int], np.ndarray] = {}
        self.q_b: Dict[Tuple[int, int, int, int], np.ndarray] = {}
        self.visits: Dict[Tuple[Tuple[int, int, int, int], int], int] = {}
        self._pending: Dict[int, Tuple[Tuple[int, int, int, int], int]] = {}

        self._tracker = _DemandSupplyTracker(self.sector_map)
        if empirical_demand is not None:
            self._tracker.empirical_demand = np.asarray(empirical_demand, dtype=np.float64)
        self._td_history: Deque[float] = deque(maxlen=200)
        self.fallback_triggered: bool = False
        self.fallback_policy = MEXCLPPolicy(graph, self.sector_map)
        self.steps: int = 0

    def reset_episode_state(self) -> None:
        """Clears per-episode trackers without modifying learned q_a/q_b tables."""
        self._pending.clear()
        self._tracker.reset()
        self.fallback_policy.reset_episode_state()

    def _get_q(self, table: Dict[Tuple[int, int, int, int], np.ndarray], state: Tuple[int, int, int, int]) -> np.ndarray:
        if state not in table:
            if not self.training:
                return np.zeros(len(ACTIONS), dtype=np.float64)
            table[state] = np.zeros(len(ACTIONS), dtype=np.float64)
        return table[state]

    def _make_state(
        self,
        sector_id: int,
        hour_of_day: float,
        same_role_occ: np.ndarray,
        demand_probs: np.ndarray,
    ) -> Tuple[int, int, int, int]:
        d_sum = max(1e-9, float(np.sum(demand_probs)))
        sec_share = float(demand_probs[sector_id]) / d_sum
        occ_cnt = int(same_role_occ[sector_id])
        is_overcrowded = int(occ_cnt >= 2 or (sec_share < 0.04 and occ_cnt >= 1))
        deficit_dir = _direction_to_highest_uncovered_demand(
            self.sector_map, sector_id, same_role_occ, demand_probs
        )
        if 6.0 <= hour_of_day < 10.0:
            rush_phase = 0
        elif 10.0 <= hour_of_day < 16.0:
            rush_phase = 1
        else:
            rush_phase = 2
        return (sector_id, is_overcrowded, deficit_dir, rush_phase)

    def __call__(self, engine: "SimulationEngine", idle_agents: List[Agent]) -> List[Tuple[int, int]]:
        if self.fallback_triggered:
            return self.fallback_policy(engine, idle_agents)
        if not idle_agents or not self.sector_map.active_sectors:
            return []

        arrived_window, _, demand_probs = self._tracker.update_demand_and_collect_events(engine)
        hour_of_day = (engine.config.start_hour_of_day + engine.t / 3600.0) % 24.0
        rng_rl = engine.rng.rl

        # Role-specific occupancy (idle + relocating) for potential shaping & anti-herding
        all_agents = list(engine.agents.values())
        occ_by_role: Dict[AgentRole, np.ndarray] = {}
        delta_phi_by_role: Dict[AgentRole, float] = {}
        for r in {a.role for a in idle_agents}:
            role_pool = [
                a for a in all_agents
                if a.role == r and a.status in (AgentStatus.IDLE, AgentStatus.RELOCATING)
            ]
            occ_r = self.sector_map.sector_occupancy(role_pool).copy()
            occ_by_role[r] = occ_r
            phi_now = compute_role_coverage_potential(self.sector_map, occ_r, demand_probs)
            phi_prev = self._tracker.prev_phi_by_role.get(r, phi_now)
            delta_phi_by_role[r] = phi_now - phi_prev
            self._tracker.prev_phi_by_role[r] = phi_now

        moves: List[Tuple[int, int]] = []
        for ag in sorted(idle_agents, key=lambda a: a.id):
            if ag.idle_since_t > 0.0 and (engine.t - ag.idle_since_t) < self.min_idle_s:
                continue

            old_sec = self.sector_map.sector_of_node(ag.current_node)
            occ_r = occ_by_role[ag.role]
            state = self._make_state(old_sec, hour_of_day, occ_r, demand_probs)

            if self.training and ag.id in self._pending:
                prev_s, prev_a = self._pending[ag.id]
                reward = self._tracker.compute_agent_reward(
                    ag, arrived_window, delta_phi_by_role.get(ag.role, 0.0)
                )
                self.visits[(prev_s, prev_a)] = self.visits.get((prev_s, prev_a), 0) + 1
                lr = (
                    1.0 / ((1.0 + self.visits[(prev_s, prev_a)]) ** 0.6)
                    if self.decay_lr
                    else self.eta
                )
                if float(rng_rl.random()) < 0.5:
                    qa_s = self._get_q(self.q_a, prev_s)
                    qa_next = self._get_q(self.q_a, state)
                    qb_next = self._get_q(self.q_b, state)
                    a_star = int(np.argmax(qa_next))
                    td = reward + self.gamma * qb_next[a_star] - qa_s[prev_a]
                    qa_s[prev_a] += lr * td
                else:
                    qb_s = self._get_q(self.q_b, prev_s)
                    qb_next = self._get_q(self.q_b, state)
                    qa_next = self._get_q(self.q_a, state)
                    a_star = int(np.argmax(qb_next))
                    td = reward + self.gamma * qa_next[a_star] - qb_s[prev_a]
                    qb_s[prev_a] += lr * td

                self._td_history.append(abs(float(td)))
                if (not math.isfinite(td)) or (
                    len(self._td_history) >= 50 and (sum(self._td_history) / len(self._td_history)) > 50.0
                ):
                    self.fallback_triggered = True
                    return self.fallback_policy(engine, idle_agents)
            else:
                # Sync prev_energy baseline cleanly
                self._tracker.prev_energy_j[ag.id] = ag.total_energy_consumed_j

            valid_acts = self.sector_map.valid_actions(old_sec)
            if self.training and float(rng_rl.random()) < self.epsilon:
                act = int(valid_acts[int(rng_rl.integers(0, len(valid_acts)))])
            else:
                q_sum = self._get_q(self.q_a, state) + self._get_q(self.q_b, state)
                masked = np.full(len(ACTIONS), -np.inf, dtype=np.float64)
                masked[valid_acts] = q_sum[valid_acts]
                act = int(np.argmax(masked))

            self._pending[ag.id] = (state, act)
            self.steps += 1
            if self.training:
                frac = min(1.0, self.steps / self.eps_decay_steps)
                self.epsilon = self.eps_start - frac * (self.eps_start - self.eps_end)

            new_sec = self.sector_map.step_sector(old_sec, act)
            occ_r[old_sec] = max(0, occ_r[old_sec] - 1)
            occ_r[new_sec] += 1
            if new_sec != old_sec:
                moves.append((ag.id, self.sector_map.anchor_node(new_sec)))

        return moves


class _NumpyMLP:
    """Pure-NumPy 2-hidden-layer ReLU MLP (input_dim -> 64 -> 64 -> 5) with Adam."""

    def __init__(
        self,
        input_dim: int,
        hidden1: int = 64,
        hidden2: int = 64,
        out_dim: int = 5,
        lr: float = 1e-3,
        rng: Optional[np.random.Generator] = None,
    ):
        g = rng or np.random.default_rng(42)
        self.lr = float(lr)
        self.beta1 = 0.9
        self.beta2 = 0.999
        self.eps = 1e-8
        self.t_adam = 0

        self.params: Dict[str, np.ndarray] = {
            "W1": g.normal(0.0, math.sqrt(2.0 / max(1, input_dim)), (input_dim, hidden1)),
            "b1": np.zeros(hidden1, dtype=np.float64),
            "W2": g.normal(0.0, math.sqrt(2.0 / hidden1), (hidden1, hidden2)),
            "b2": np.zeros(hidden2, dtype=np.float64),
            "W3": g.normal(0.0, math.sqrt(2.0 / hidden2), (hidden2, out_dim)),
            "b3": np.zeros(out_dim, dtype=np.float64),
        }
        self.m: Dict[str, np.ndarray] = {k: np.zeros_like(v) for k, v in self.params.items()}
        self.v: Dict[str, np.ndarray] = {k: np.zeros_like(v) for k, v in self.params.items()}

    def copy_weights_from(self, other: "_NumpyMLP") -> None:
        for k in self.params:
            self.params[k] = other.params[k].copy()

    def forward(self, x: np.ndarray) -> Tuple[np.ndarray, Tuple[np.ndarray, ...]]:
        z1 = x @ self.params["W1"] + self.params["b1"]
        a1 = np.maximum(0.0, z1)
        z2 = a1 @ self.params["W2"] + self.params["b2"]
        a2 = np.maximum(0.0, z2)
        out = a2 @ self.params["W3"] + self.params["b3"]
        return out, (x, z1, a1, z2, a2)

    def predict(self, x: np.ndarray) -> np.ndarray:
        if x.ndim == 1:
            out, _ = self.forward(x[None, :])
            return out[0]
        out, _ = self.forward(x)
        return out

    def train_huber_batch(
        self,
        states: np.ndarray,
        actions: np.ndarray,
        targets: np.ndarray,
        grad_clip: float = 5.0,
    ) -> float:
        bsz = states.shape[0]
        preds, (x, z1, a1, z2, a2) = self.forward(states)
        q_pred = preds[np.arange(bsz), actions]
        diff = q_pred - targets

        # Huber loss (delta = 1.0)
        abs_d = np.abs(diff)
        loss = float(np.mean(np.where(abs_d <= 1.0, 0.5 * diff * diff, abs_d - 0.5)))

        d_q = np.clip(diff, -1.0, 1.0) / float(bsz)
        d_out = np.zeros_like(preds)
        d_out[np.arange(bsz), actions] = d_q

        # Backprop
        dW3 = a2.T @ d_out
        db3 = np.sum(d_out, axis=0)
        da2 = d_out @ self.params["W3"].T
        dz2 = da2 * (z2 > 0.0)

        dW2 = a1.T @ dz2
        db2 = np.sum(dz2, axis=0)
        da1 = dz2 @ self.params["W2"].T
        dz1 = da1 * (z1 > 0.0)

        dW1 = x.T @ dz1
        db1 = np.sum(dz1, axis=0)

        grads = {
            "W1": dW1, "b1": db1,
            "W2": dW2, "b2": db2,
            "W3": dW3, "b3": db3,
        }

        # Global gradient norm clip
        total_norm = math.sqrt(sum(float(np.sum(g * g)) for g in grads.values()))
        if total_norm > grad_clip and total_norm > 0.0:
            scale = grad_clip / total_norm
            for k in grads:
                grads[k] *= scale

        # Adam update
        self.t_adam += 1
        b1_corr = 1.0 - self.beta1 ** self.t_adam
        b2_corr = 1.0 - self.beta2 ** self.t_adam
        for k, g in grads.items():
            self.m[k] = self.beta1 * self.m[k] + (1.0 - self.beta1) * g
            self.v[k] = self.beta2 * self.v[k] + (1.0 - self.beta2) * (g * g)
            m_hat = self.m[k] / b1_corr
            v_hat = self.v[k] / b2_corr
            self.params[k] -= self.lr * m_hat / (np.sqrt(v_hat) + self.eps)

        return loss


class NumpyDoubleDQNPolicy:
    """
    Pure-NumPy Double DQN Repositioning Policy (2-layer MLP, circular replay buffer,
    Huber loss, target network sync, CRN-isolated rng.rl, and MEXCLP fallback).
    """

    def __init__(
        self,
        graph: DirectedGraph,
        sector_map: Optional[SectorMap] = None,
        gamma: float = 0.97,
        lr: float = 1e-3,
        batch_size: int = 32,
        replay_capacity: int = 50_000,
        target_sync_steps: int = 1000,
        eps_start: float = 1.0,
        eps_end: float = 0.05,
        eps_decay_steps: int = 200_000,
        training: bool = True,
        init_seed: int = 42,
        input_dim: Optional[int] = None,
        min_idle_s: float = 30.0,
        empirical_demand: Optional[np.ndarray] = None,
    ):
        self.graph = graph
        self.sector_map = sector_map or SectorMap(graph)
        self.gamma = float(gamma)
        self.batch_size = int(batch_size)
        self.replay_capacity = int(replay_capacity)
        self.target_sync_steps = max(1, int(target_sync_steps))
        self.epsilon = float(eps_start)
        self.eps_start = float(eps_start)
        self.eps_end = float(eps_end)
        self.eps_decay_steps = max(1, int(eps_decay_steps))
        self.training = bool(training)
        self.min_idle_s = float(min_idle_s)

        self.input_dim = input_dim if input_dim is not None else (4 + 2 * self.sector_map.num_sectors)
        init_rng = np.random.default_rng(init_seed)
        self.q_online = _NumpyMLP(self.input_dim, 64, 64, len(ACTIONS), lr=lr, rng=init_rng)
        self.q_target = _NumpyMLP(self.input_dim, 64, 64, len(ACTIONS), lr=lr, rng=init_rng)
        self.q_target.copy_weights_from(self.q_online)

        # Circular replay buffer
        self._buf_s = np.zeros((self.replay_capacity, self.input_dim), dtype=np.float64)
        self._buf_a = np.zeros(self.replay_capacity, dtype=np.int64)
        self._buf_r = np.zeros(self.replay_capacity, dtype=np.float64)
        self._buf_s2 = np.zeros((self.replay_capacity, self.input_dim), dtype=np.float64)
        self._buf_done = np.zeros(self.replay_capacity, dtype=np.float64)
        self._buf_pos = 0
        self._buf_size = 0

        self.grad_steps: int = 0
        self.target_syncs: int = 0
        self.last_loss: float = 0.0
        self.steps: int = 0

        self._pending: Dict[int, Tuple[np.ndarray, int]] = {}
        self._tracker = _DemandSupplyTracker(self.sector_map)
        self._loss_history: Deque[float] = deque(maxlen=200)
        self.fallback_triggered: bool = False
        self.fallback_policy = MEXCLPPolicy(graph, self.sector_map)

    def reset_episode_state(self) -> None:
        """Clears per-episode trackers without modifying neural weights or replay buffer."""
        self._pending.clear()
        self._tracker.reset()
        self.fallback_policy.reset_episode_state()

    def encode_state(
        self,
        sector_id: int,
        hour_of_day: float,
        occ: np.ndarray,
        demand: np.ndarray,
    ) -> np.ndarray:
        sx, sy = self.sector_map.sector_center_norm(sector_id)
        angle = 2.0 * math.pi * (hour_of_day / 24.0)
        occ_norm = occ.astype(np.float64) / max(1.0, float(np.sum(occ)))
        dem_norm = demand.astype(np.float64) / max(1.0, float(np.sum(demand)))
        return np.concatenate(([sx, sy, math.sin(angle), math.cos(angle)], occ_norm, dem_norm))

    def observe_transition(
        self,
        state: np.ndarray,
        action: int,
        reward: float,
        next_state: np.ndarray,
        done: bool = False,
    ) -> None:
        idx = self._buf_pos
        self._buf_s[idx] = state
        self._buf_a[idx] = int(action)
        self._buf_r[idx] = float(reward)
        self._buf_s2[idx] = next_state
        self._buf_done[idx] = 1.0 if done else 0.0
        self._buf_pos = (self._buf_pos + 1) % self.replay_capacity
        self._buf_size = min(self.replay_capacity, self._buf_size + 1)

    def train_step(self, rng_rl: np.random.Generator) -> Optional[float]:
        if self._buf_size < self.batch_size:
            return None
        idxs = rng_rl.integers(0, self._buf_size, size=self.batch_size)
        s_b = self._buf_s[idxs]
        a_b = self._buf_a[idxs]
        r_b = self._buf_r[idxs]
        s2_b = self._buf_s2[idxs]
        d_b = self._buf_done[idxs]

        # Double DQN target: argmax from online network, evaluated by target network
        q_next_online = self.q_online.predict(s2_b)
        best_next_actions = np.argmax(q_next_online, axis=1)
        q_next_target = self.q_target.predict(s2_b)
        target_vals = q_next_target[np.arange(self.batch_size), best_next_actions]
        y = r_b + self.gamma * (1.0 - d_b) * target_vals

        loss = self.q_online.train_huber_batch(s_b, a_b, y, grad_clip=5.0)
        self.last_loss = loss
        self.grad_steps += 1
        self._loss_history.append(loss)

        if self.grad_steps % self.target_sync_steps == 0:
            self.q_target.copy_weights_from(self.q_online)
            self.target_syncs += 1

        if (not math.isfinite(loss)) or (
            len(self._loss_history) >= 50 and (sum(self._loss_history) / len(self._loss_history)) > 50.0
        ):
            self.fallback_triggered = True

        return loss

    def __call__(self, engine: "SimulationEngine", idle_agents: List[Agent]) -> List[Tuple[int, int]]:
        if self.fallback_triggered:
            return self.fallback_policy(engine, idle_agents)
        if not idle_agents or not self.sector_map.active_sectors:
            return []

        arrived_window, _, demand_probs = self._tracker.update_demand_and_collect_events(engine)
        hour_of_day = (engine.config.start_hour_of_day + engine.t / 3600.0) % 24.0
        rng_rl = engine.rng.rl

        all_agents = list(engine.agents.values())
        occ_by_role: Dict[AgentRole, np.ndarray] = {}
        delta_phi_by_role: Dict[AgentRole, float] = {}
        for r in {a.role for a in idle_agents}:
            role_pool = [
                a for a in all_agents
                if a.role == r and a.status in (AgentStatus.IDLE, AgentStatus.RELOCATING)
            ]
            occ_r = self.sector_map.sector_occupancy(role_pool).copy()
            occ_by_role[r] = occ_r
            phi_now = compute_role_coverage_potential(self.sector_map, occ_r, demand_probs)
            phi_prev = self._tracker.prev_phi_by_role.get(r, phi_now)
            delta_phi_by_role[r] = phi_now - phi_prev
            self._tracker.prev_phi_by_role[r] = phi_now

        moves: List[Tuple[int, int]] = []
        for ag in sorted(idle_agents, key=lambda a: a.id):
            if ag.idle_since_t > 0.0 and (engine.t - ag.idle_since_t) < self.min_idle_s:
                continue

            old_sec = self.sector_map.sector_of_node(ag.current_node)
            occ_r = occ_by_role[ag.role]
            s_vec = self.encode_state(old_sec, hour_of_day, occ_r, demand_probs)

            if self.training and ag.id in self._pending:
                prev_s, prev_a = self._pending[ag.id]
                reward = self._tracker.compute_agent_reward(
                    ag, arrived_window, delta_phi_by_role.get(ag.role, 0.0)
                )
                self.observe_transition(prev_s, prev_a, reward, s_vec, done=False)
                self.train_step(rng_rl)
                if self.fallback_triggered:
                    return self.fallback_policy(engine, idle_agents)
            else:
                self._tracker.prev_energy_j[ag.id] = ag.total_energy_consumed_j

            valid_acts = self.sector_map.valid_actions(old_sec)
            if self.training and float(rng_rl.random()) < self.epsilon:
                act = int(valid_acts[int(rng_rl.integers(0, len(valid_acts)))])
            else:
                q_vals = self.q_online.predict(s_vec)
                masked = np.full(len(ACTIONS), -np.inf, dtype=np.float64)
                masked[valid_acts] = q_vals[valid_acts]
                act = int(np.argmax(masked))

            self._pending[ag.id] = (s_vec, act)
            self.steps += 1
            if self.training:
                frac = min(1.0, self.steps / self.eps_decay_steps)
                self.epsilon = self.eps_start - frac * (self.eps_start - self.eps_end)

            new_sec = self.sector_map.step_sector(old_sec, act)
            occ_r[old_sec] = max(0, occ_r[old_sec] - 1)
            occ_r[new_sec] += 1
            if new_sec != old_sec:
                moves.append((ag.id, self.sector_map.anchor_node(new_sec)))

        return moves
