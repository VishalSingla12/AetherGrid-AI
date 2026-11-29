"""Deterministic Hybrid Simulation Engine & Invariant Verification Loop (Phase A)."""
from dataclasses import dataclass, field
import math
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import numpy as np

from .agents import (
    Agent,
    AgentRole,
    AgentStatus,
    advance_agent_kinematics,
)
from .congestion import CongestionManager
from .graph import DirectedGraph
from .hazards import HazardManager
from .incidents import (
    CATEGORY_SPEC,
    Incident,
    IncidentCategory,
    IncidentStatus,
    NHPPIncidentGenerator,
)
from .pricing import CostModelParameters
from .rng import DeterministicRNG, canonical_sha256
from .traversal import find_shortest_path
from .weather import WeatherManager, WeatherType

DispatcherCallback = Callable[
    ["SimulationEngine", List[Agent], List[Incident]],
    List[Tuple[int, int]],  # [(agent_id, incident_id), ...]
]
RepositionCallback = Callable[
    ["SimulationEngine", List[Agent]],
    List[Tuple[int, int]],  # [(agent_id, target_node_id), ...]
]


def wilson_interval(successes: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    """Calculates Wilson score 95% confidence interval for binomial proportion."""
    if n <= 0:
        return (0.0, 1.0)
    p = float(successes) / float(n)
    denom = 1.0 + (z * z) / float(n)
    center = (p + (z * z) / (2.0 * float(n))) / denom
    margin = (z * math.sqrt((p * (1.0 - p)) / float(n) + (z * z) / (4.0 * float(n) * float(n)))) / denom
    return (max(0.0, center - margin), min(1.0, center + margin))


@dataclass
class SimulationConfig:
    seed: int = 42
    dt_s: float = 1.0
    batch_window_s: float = 5.0
    rl_period_s: float = 30.0
    horizon_s: float = 3600.0             # 1 hour default
    drain_after_horizon: bool = True      # finish buffered/active calls after horizon_s
    max_drain_s: float = 3600.0
    lambda_0_per_hour: float = 18.0
    start_hour_of_day: float = 7.0
    congestion_tau_s: float = 86.56       # t_half = 60s per Math Blueprint A2
    allow_relocation_preempt: bool = True
    strict_invariants: bool = True
    traffic_profile: Optional[Any] = None
    collision_rate_per_hour: float = 0.0


@dataclass
class SimulationReport:
    seed: int
    total_ticks: int
    sim_duration_s: float
    incidents_generated: int
    incidents_completed: int
    incidents_unserved: int
    mean_response_s: float
    weighted_response_s: float
    sla_rate: float
    sla_wilson_95: Tuple[float, float]
    breaches: int
    total_energy_j: float
    mean_queue_len: float
    replans: int
    invariant_violations: int
    log_sha256: str


def nearest_idle_dispatcher(
    engine: "SimulationEngine",
    available_agents: List[Agent],
    buffered_incidents: List[Incident],
) -> List[Tuple[int, int]]:
    """
    Built-in Phase A Baseline Dispatcher.
    Sorts incidents by priority (-current_weight, deadline_s, id), finds best lexicographical
    eligible agent by traversal travel cost.
    """
    sorted_incidents = sorted(
        buffered_incidents,
        key=lambda inc: (-inc.current_weight, inc.deadline_s, inc.id),
    )
    unassigned_agents = {a.id: a for a in available_agents}
    assignments: List[Tuple[int, int]] = []

    for inc in sorted_incidents:
        if not unassigned_agents:
            break

        # Filter eligible agents by role
        eligible = [
            a for a in unassigned_agents.values()
            if a.can_serve(inc.category) and a.is_dispatchable(engine.config.allow_relocation_preempt)
        ]
        if not eligible:
            continue

        best_agent_id: Optional[int] = None
        best_cost = float("inf")

        for agent in sorted(eligible, key=lambda a: a.id):
            origin_node = agent.current_node
            # If agent is currently mid-edge, route starts from exit node of active_edge
            if agent.active_edge is not None:
                origin_node = agent.active_edge[1]

            if origin_node == inc.node_id:
                route_cost = 0.0
            else:
                r = find_shortest_path(
                    engine.graph,
                    origin_node,
                    inc.node_id,
                    weather_multiplier=engine.weather_mgr.multiplier,
                    params=engine.cost_params,
                    is_siren=agent.is_emergency,
                )
                route_cost = r.total_cost_seconds if r.success else float("inf")

            if route_cost < best_cost:
                best_cost = route_cost
                best_agent_id = agent.id

        if best_agent_id is not None and not math.isinf(best_cost):
            assignments.append((best_agent_id, inc.id))
            del unassigned_agents[best_agent_id]

    return assignments


class SimulationEngine:
    """
    Deterministic hybrid simulation engine coordinating continuous kinematics,
    discrete NHPP demand, topological disruption responses, and runtime invariants.
    """

    def __init__(
        self,
        graph: DirectedGraph,
        config: Optional[SimulationConfig] = None,
        agents: Optional[List[Agent]] = None,
        dispatcher_cb: Optional[DispatcherCallback] = None,
        reposition_cb: Optional[RepositionCallback] = None,
        traffic_profile: Optional[Any] = None,
    ):
        if isinstance(config, list):
            # Support both (graph, config, agents) and (graph, agents, config) positional order
            agents, config = config, (agents if isinstance(agents, SimulationConfig) else None)
        self.graph = graph
        self.config = config or SimulationConfig()
        self.traffic_profile = traffic_profile if traffic_profile is not None else self.config.traffic_profile
        self.rng = DeterministicRNG.from_seed(self.config.seed)

        # Simulation clock and counters
        self.t: float = 0.0
        self.tick_count: int = 0
        self.replans_count: int = 0
        self.invariant_violations: int = 0

        # Subsystems
        self.cost_params = CostModelParameters()
        self.congestion_mgr = CongestionManager(self.graph, smoothing_time_constant=self.config.congestion_tau_s)
        self.hazard_mgr = HazardManager(self.graph)
        self.weather_mgr = WeatherManager(WeatherType.CLEAR)
        self._last_topology_version: int = self.graph.topology_version

        # Spatial sector mapping for TrafficProfile (if enabled)
        self._node_to_sector: Dict[int, int] = {}
        self._sector_nodes: Dict[int, List[int]] = {s: [] for s in range(16)}
        self._last_bg_quarter_hour: int = -1
        self._collision_hazards: List[Dict[str, Any]] = []
        self._pending_hazard_idx: int = 0

        if self.traffic_profile is not None and self.graph.nodes:
            xs = [n.x for n in self.graph.nodes.values()]
            ys = [n.y for n in self.graph.nodes.values()]
            min_x, max_x = min(xs), max(xs)
            min_y, max_y = min(ys), max(ys)
            span_x = max(1e-6, max_x - min_x)
            span_y = max(1e-6, max_y - min_y)
            for nid in sorted(self.graph.nodes.keys()):
                node = self.graph.nodes[nid]
                sc = min(3, max(0, int((node.x - min_x) / span_x * 4)))
                sr = min(3, max(0, int((node.y - min_y) / span_y * 4)))
                sec = sr * 4 + sc
                self._node_to_sector[nid] = sec
                self._sector_nodes[sec].append(nid)

        # Incident state
        self.generator = NHPPIncidentGenerator(
            self.graph,
            self.rng,
            lambda_0_per_hour=self.config.lambda_0_per_hour,
            start_hour_of_day=self.config.start_hour_of_day,
            traffic_profile=self.traffic_profile,
            sector_nodes=self._sector_nodes if self.traffic_profile is not None else None,
        )
        self._all_incidents: List[Incident] = self.generator.generate_all(self.config.horizon_s)

        if self.traffic_profile is not None and self.config.collision_rate_per_hour > 0.0:
            col_events = self.traffic_profile.sample_collision_events(
                self.graph,
                self._sector_nodes,
                self.rng.arrivals,
                self.rng.marks,
                self.config.horizon_s,
                self.config.start_hour_of_day,
                rate_per_hour=self.config.collision_rate_per_hour,
            )
            role_to_cat = {
                "ambulance": IncidentCategory.EMERGENCY_MEDICAL,
                "police": IncidentCategory.POLICE_RESPONSE,
                "fire_engine": IncidentCategory.STRUCTURE_FIRE,
            }
            for ev in col_events:
                self._collision_hazards.append(ev)
                for r_name in ev["roles"]:
                    cat = role_to_cat[r_name]
                    spec = CATEGORY_SPEC[cat]
                    m_s, s_s = spec.service_mean_s, spec.service_std_s
                    sigma_sq = math.log(1.0 + (s_s * s_s) / (m_s * m_s))
                    mu_ln = math.log(m_s) - 0.5 * sigma_sq
                    svc_dur = float(self.rng.service.lognormal(mean=mu_ln, sigma=math.sqrt(sigma_sq)))
                    self._all_incidents.append(
                        Incident(
                            id=-1,
                            category=cat,
                            node_id=ev["node_id"],
                            arrival_time_s=ev["time_s"],
                            deadline_s=ev["time_s"] + spec.sla_seconds,
                            earliest_time_s=ev["time_s"],
                            base_weight=spec.base_weight,
                            current_weight=spec.base_weight,
                            service_duration_s=svc_dur,
                        )
                    )
            self._all_incidents.sort(key=lambda inc: (inc.arrival_time_s, inc.node_id, inc.category.value))
            for new_idx, inc in enumerate(self._all_incidents):
                inc.id = new_idx
            self._collision_hazards.sort(key=lambda ev: ev["time_s"])

        self.incidents: Dict[int, Incident] = {inc.id: inc for inc in self._all_incidents}
        self._pending_arrival_idx: int = 0
        self.buffered_ids: List[int] = []
        self.breach_log: List[int] = []
        self.queue_len_samples: List[int] = []

        # Fleet
        if agents is not None:
            self.agents: Dict[int, Agent] = {a.id: a for a in agents}
        else:
            self.agents = self._create_default_fleet()

        # Callbacks
        self.dispatcher_cb: DispatcherCallback = dispatcher_cb or nearest_idle_dispatcher
        self.reposition_cb: Optional[RepositionCallback] = reposition_cb

        # Precompute nearest chargers / depots
        self._charger_nodes = [nid for nid, n in self.graph.nodes.items() if n.is_charging_station or n.is_depot]
        if not self._charger_nodes:
            self._charger_nodes = list(self.graph.nodes.keys())[:1]

    def _create_default_fleet(self) -> Dict[int, Agent]:
        """Constructs balanced default fleet across designated depots."""
        depot_nodes = [nid for nid, n in self.graph.nodes.items() if n.is_depot]
        if not depot_nodes:
            depot_nodes = list(self.graph.nodes.keys())[:2]

        agents: Dict[int, Agent] = {}
        fleet_roles = [
            (AgentRole.AMBULANCE, 4),
            (AgentRole.FIRE_ENGINE, 2),
            (AgentRole.POLICE, 3),
            (AgentRole.VAN, 4),
            (AgentRole.DRONE, 2),
        ]
        aid = 0
        for role, count in fleet_roles:
            for _ in range(count):
                d_node = depot_nodes[aid % len(depot_nodes)]
                agents[aid] = Agent(id=aid, role=role, current_node=d_node, battery=1.0)
                aid += 1
        return agents

    def _find_nearest_charger(self, from_node: int) -> int:
        """Finds closest charging station or depot by Euclidean distance."""
        u_node = self.graph.nodes.get(from_node)
        if not u_node:
            return self._charger_nodes[0]
        return min(
            self._charger_nodes,
            key=lambda cid: math.hypot(self.graph.nodes[cid].x - u_node.x, self.graph.nodes[cid].y - u_node.y),
        )

    def step(self) -> None:
        """
        Executes one normative tick (dt) following the strict 8-step simulation pipeline.
        """
        dt = self.config.dt_s
        edges_entered_this_tick: List[Tuple[int, int]] = []
        prev_batteries: Dict[int, float] = {a.id: a.battery for a in self.agents.values()}
        prev_statuses: Dict[int, AgentStatus] = {a.id: a.status for a in self.agents.values()}

        # ---------------------------------------------------------------------
        # 1. Drain arrivals & escalate priorities
        # ---------------------------------------------------------------------
        while (
            self._pending_arrival_idx < len(self._all_incidents)
            and self._all_incidents[self._pending_arrival_idx].arrival_time_s <= self.t + 1e-9
        ):
            inc = self._all_incidents[self._pending_arrival_idx]
            self.buffered_ids.append(inc.id)
            self._pending_arrival_idx += 1

        for inc_id in self.buffered_ids:
            self.incidents[inc_id].escalate(self.t)
        for a in self.agents.values():
            if a.assigned_incident_id is not None:
                self.incidents[a.assigned_incident_id].escalate(self.t)

        self.queue_len_samples.append(len(self.buffered_ids))

        # ---------------------------------------------------------------------
        # 2. Environment step (congestion, hazards, weather, traffic_profile)
        # ---------------------------------------------------------------------
        if self.traffic_profile is not None:
            hour_now = (self.config.start_hour_of_day + self.t / 3600.0) % 24.0
            q_hour = int(hour_now * 4.0)
            if q_hour != self._last_bg_quarter_hour:
                self._last_bg_quarter_hour = q_hour
                bg_map = self.traffic_profile.build_edge_bg_map(
                    self.graph, self._node_to_sector, hour_now
                )
                self.congestion_mgr.apply_background_profile(bg_map)

            while (
                self._pending_hazard_idx < len(self._collision_hazards)
                and self._collision_hazards[self._pending_hazard_idx]["time_s"] <= self.t + 1e-9
            ):
                ev = self._collision_hazards[self._pending_hazard_idx]
                self._pending_hazard_idx += 1
                nd = self.graph.nodes.get(ev["node_id"])
                if nd is not None:
                    self.hazard_mgr.inject_spatial_hazard(
                        nd.x,
                        nd.y,
                        radius_meters=220.0,
                        penalty_beta=60.0,
                        duration_seconds=float(ev.get("hazard_duration_s", 900.0)),
                    )

        self.congestion_mgr.step(dt)
        self.hazard_mgr.step(dt)
        self.weather_mgr.step(dt)

        # ---------------------------------------------------------------------
        # 3. Topology-triggered replan (within 1 tick for H3)
        # ---------------------------------------------------------------------
        if self.graph.topology_version != self._last_topology_version:
            for agent in sorted(self.agents.values(), key=lambda a: a.id):
                if agent.status in (AgentStatus.ENROUTE, AgentStatus.SEEKING_CHARGER, AgentStatus.RELOCATING):
                    if agent.target_node is None or not agent.route:
                        continue

                    # Check remaining edges on route
                    needs_replan = False
                    start_replan_node = agent.current_node

                    if agent.active_edge is not None:
                        # Agent is mid-edge: grace exit ensures it reaches active_edge[1] cleanly
                        start_replan_node = agent.active_edge[1]
                        remaining_slice = agent.route[agent.route_index + 1:]
                    else:
                        remaining_slice = agent.route[agent.route_index:]

                    for k in range(len(remaining_slice) - 1):
                        u_k, v_k = remaining_slice[k], remaining_slice[k + 1]
                        edge_k = self.graph.get_edge(u_k, v_k)
                        if edge_k is None or (not edge_k.is_open) or ((u_k, v_k) in self.graph.closed_edges) or edge_k.is_hazard:
                            needs_replan = True
                            break

                    if needs_replan and start_replan_node != agent.target_node:
                        replan_res = find_shortest_path(
                            self.graph,
                            start_replan_node,
                            agent.target_node,
                            weather_multiplier=self.weather_mgr.multiplier,
                            params=self.cost_params,
                            is_siren=agent.siren_active,
                        )
                        self.replans_count += 1
                        if replan_res.success and len(replan_res.path) >= 1:
                            if agent.active_edge is not None:
                                agent.route = [agent.active_edge[0]] + replan_res.path
                                agent.route_index = 0
                            else:
                                agent.route = replan_res.path
                                agent.route_index = 0

            self._last_topology_version = self.graph.topology_version

        # ---------------------------------------------------------------------
        # 4. Pre-dispatch FSM guards (sorted by agent.id)
        # ---------------------------------------------------------------------
        for agent in sorted(self.agents.values(), key=lambda a: a.id):
            # Guard 1: Preempt on critical battery
            if agent.status in (AgentStatus.ENROUTE, AgentStatus.RELOCATING) and agent.battery < agent.energy.preempt_soc:
                if agent.status == AgentStatus.ENROUTE and agent.assigned_incident_id is not None:
                    # Release incident back to BUFFERED queue preserving original arrival_time_s
                    inc = self.incidents[agent.assigned_incident_id]
                    inc.status = IncidentStatus.BUFFERED
                    inc.assigned_agent_id = None
                    inc.dispatch_time_s = None
                    self.buffered_ids.append(inc.id)
                    agent.assigned_incident_id = None

                charger = self._find_nearest_charger(agent.current_node)
                agent.status = AgentStatus.SEEKING_CHARGER
                agent.target_node = charger
                replan_res = find_shortest_path(
                    self.graph, agent.current_node, charger,
                    weather_multiplier=self.weather_mgr.multiplier, params=self.cost_params, is_siren=False
                )
                self.replans_count += 1
                agent.route = replan_res.path if replan_res.success else [agent.current_node, charger]
                agent.route_index = 0
                continue

            # Guard 2: Low battery while idle
            if agent.status == AgentStatus.IDLE and agent.battery < agent.energy.low_idle_soc:
                curr_node_data = self.graph.nodes.get(agent.current_node)
                if curr_node_data and (curr_node_data.is_charging_station or curr_node_data.is_depot):
                    agent.status = AgentStatus.RECHARGING
                    agent.target_node = None
                    agent.route = []
                else:
                    charger = self._find_nearest_charger(agent.current_node)
                    agent.status = AgentStatus.SEEKING_CHARGER
                    agent.target_node = charger
                    replan_res = find_shortest_path(
                        self.graph, agent.current_node, charger,
                        weather_multiplier=self.weather_mgr.multiplier, params=self.cost_params, is_siren=False
                    )
                    self.replans_count += 1
                    agent.route = replan_res.path if replan_res.success else [agent.current_node, charger]
                    agent.route_index = 0
                continue

            # Guard 3: Charging completion
            if agent.status == AgentStatus.RECHARGING and agent.battery >= agent.energy.ready_soc:
                agent.status = AgentStatus.IDLE
                agent.idle_since_t = self.t
                agent.target_node = None
                agent.route = []
                continue

            # Guard 4: Service completion
            if agent.status == AgentStatus.SERVICING and agent.service_remaining_s <= 0.0:
                if agent.assigned_incident_id is not None:
                    inc = self.incidents[agent.assigned_incident_id]
                    inc.status = IncidentStatus.COMPLETED
                    inc.completion_time_s = self.t
                    agent.assigned_incident_id = None
                agent.status = AgentStatus.IDLE
                agent.idle_since_t = self.t
                agent.target_node = None
                agent.route = []

        # ---------------------------------------------------------------------
        # 5. Batch assignment (every batch_window_s ticks)
        # ---------------------------------------------------------------------
        batch_ticks = max(1, int(round(self.config.batch_window_s / dt)))
        if self.tick_count % batch_ticks == 0 and self.buffered_ids:
            dispatchable_agents = [
                a for a in self.agents.values()
                if a.is_dispatchable(self.config.allow_relocation_preempt)
            ]
            buffered_incidents = [self.incidents[iid] for iid in self.buffered_ids]

            pairs = self.dispatcher_cb(self, dispatchable_agents, buffered_incidents)
            for agent_id, inc_id in sorted(pairs, key=lambda p: p[0]):
                if inc_id not in self.buffered_ids or agent_id not in self.agents:
                    continue

                agent = self.agents[agent_id]
                inc = self.incidents[inc_id]

                # Clear previous relocation state if agent was relocating
                agent.status = AgentStatus.ENROUTE
                agent.assigned_incident_id = inc.id
                agent.target_node = inc.node_id

                inc.status = IncidentStatus.ASSIGNED
                inc.assigned_agent_id = agent.id
                inc.dispatch_time_s = self.t
                self.buffered_ids.remove(inc.id)

                # Route to incident
                start_routing_node = agent.current_node
                if agent.active_edge is not None:
                    start_routing_node = agent.active_edge[1]

                agent.path_trace = [start_routing_node]

                if start_routing_node == inc.node_id:
                    agent.route = [start_routing_node]
                    agent.route_index = 0
                else:
                    r_res = find_shortest_path(
                        self.graph,
                        start_routing_node,
                        inc.node_id,
                        weather_multiplier=self.weather_mgr.multiplier,
                        params=self.cost_params,
                        is_siren=agent.is_emergency,
                    )
                    self.replans_count += 1
                    if r_res.success:
                        if agent.active_edge is not None:
                            agent.route = [agent.active_edge[0]] + r_res.path
                            agent.route_index = 0
                        else:
                            agent.route = r_res.path
                            agent.route_index = 0
                    else:
                        agent.route = [start_routing_node, inc.node_id]
                        agent.route_index = 0

        # ---------------------------------------------------------------------
        # 6. RL Repositioning (every rl_period_s ticks)
        # ---------------------------------------------------------------------
        rl_ticks = max(1, int(round(self.config.rl_period_s / dt)))
        if self.tick_count % rl_ticks == 0 and self.reposition_cb is not None:
            strictly_idle = [
                a for a in self.agents.values()
                if a.status == AgentStatus.IDLE and a.battery >= a.energy.low_idle_soc
            ]
            repos = self.reposition_cb(self, strictly_idle)
            for agent_id, target_nid in sorted(repos, key=lambda p: p[0]):
                if agent_id in self.agents and self.agents[agent_id].status == AgentStatus.IDLE:
                    ag = self.agents[agent_id]
                    ag.status = AgentStatus.RELOCATING
                    ag.target_node = target_nid
                    r_res = find_shortest_path(
                        self.graph, ag.current_node, target_nid,
                        weather_multiplier=self.weather_mgr.multiplier, params=self.cost_params, is_siren=False
                    )
                    self.replans_count += 1
                    ag.route = r_res.path if r_res.success else [ag.current_node]
                    ag.route_index = 0

        # ---------------------------------------------------------------------
        # 7. Integrate kinematics, energy & post-movement arrival guards
        # ---------------------------------------------------------------------
        for agent in sorted(self.agents.values(), key=lambda a: a.id):
            k_replans = advance_agent_kinematics(
                agent,
                self.graph,
                dt,
                weather_multiplier=self.weather_mgr.multiplier,
                params=self.cost_params,
                congestion_mgr=self.congestion_mgr,
                edges_entered_collector=edges_entered_this_tick,
            )
            self.replans_count += k_replans

            # Check destination node arrivals
            if agent.active_edge is None and agent.target_node is not None:
                if agent.current_node == agent.target_node:
                    if agent.status == AgentStatus.SEEKING_CHARGER:
                        agent.status = AgentStatus.RECHARGING
                        agent.target_node = None
                        agent.route = []
                    elif agent.status == AgentStatus.RELOCATING:
                        agent.status = AgentStatus.IDLE
                        agent.idle_since_t = self.t
                        agent.target_node = None
                        agent.route = []
                    elif agent.status == AgentStatus.ENROUTE and agent.assigned_incident_id is not None:
                        agent.status = AgentStatus.SERVICING
                        inc = self.incidents[agent.assigned_incident_id]
                        inc.status = IncidentStatus.SERVICING
                        inc.arrival_at_scene_s = self.t
                        inc.sla_met = bool(self.t <= inc.deadline_s + 1e-9)
                        if not inc.sla_met and inc.id not in self.breach_log:
                            self.breach_log.append(inc.id)
                        inc.path_trace = list(agent.path_trace) if agent.path_trace else [agent.current_node]
                        agent.service_remaining_s = inc.service_duration_s
                        agent.target_node = None
                        agent.route = []

        # ---------------------------------------------------------------------
        # 8. Assert runtime invariants (I1, I2, I3, I6)
        # ---------------------------------------------------------------------
        self._assert_invariants(edges_entered_this_tick, prev_batteries, prev_statuses)

        # Advance global clock
        self.tick_count += 1
        self.t = round(self.tick_count * dt, 6)

    def _assert_invariants(
        self,
        edges_entered_this_tick: List[Tuple[int, int]],
        prev_batteries: Dict[int, float],
        prev_statuses: Dict[int, AgentStatus],
    ) -> None:
        """Enforces mathematical invariants I1, I2, I3, and I6."""
        # Invariant I1: No agent entered a closed edge this tick
        for u, v in edges_entered_this_tick:
            if (u, v) in self.graph.closed_edges:
                self.invariant_violations += 1
                if self.config.strict_invariants:
                    raise AssertionError(f"Invariant I1 Violation: Closed edge ({u}, {v}) entered!")

        # Invariant I2: Battery bounds and strictly monotone recharging
        for aid, agent in self.agents.items():
            if not (0.0 <= agent.battery <= 1.0 + 1e-9):
                self.invariant_violations += 1
                if self.config.strict_invariants:
                    raise AssertionError(f"Invariant I2 Violation: Battery out of bounds {agent.battery} on agent {aid}")

            if prev_statuses[aid] == AgentStatus.RECHARGING and agent.status == AgentStatus.RECHARGING:
                if agent.battery < prev_batteries[aid] - 1e-12:
                    self.invariant_violations += 1
                    if self.config.strict_invariants:
                        raise AssertionError(f"Invariant I2 Violation: Charging SoC decreased from {prev_batteries[aid]} to {agent.battery}")

        # Invariant I3: Completed incidents have non-empty trace and logged SLA
        for inc in self.incidents.values():
            if inc.status == IncidentStatus.COMPLETED:
                if len(inc.path_trace) == 0:
                    self.invariant_violations += 1
                    if self.config.strict_invariants:
                        raise AssertionError(f"Invariant I3 Violation: Incident {inc.id} completed with empty path_trace")
                if inc.sla_met is None:
                    self.invariant_violations += 1
                    if self.config.strict_invariants:
                        raise AssertionError(f"Invariant I3 Violation: Incident {inc.id} completed without evaluated SLA")
                if inc.sla_met is False and inc.id not in self.breach_log:
                    self.invariant_violations += 1
                    if self.config.strict_invariants:
                        raise AssertionError(f"Invariant I3 Violation: SLA breach on {inc.id} missing from breach_log")

        # Invariant I6: Fleet conservation
        status_counts = {s: 0 for s in AgentStatus}
        for a in self.agents.values():
            status_counts[a.status] += 1
        if sum(status_counts.values()) != len(self.agents):
            self.invariant_violations += 1
            if self.config.strict_invariants:
                raise AssertionError("Invariant I6 Violation: Fleet total count mutated!")

    def run(self) -> SimulationReport:
        """Executes full simulation run up to horizon_s, plus drain phase if enabled."""
        # Horizon phase
        while self.t < self.config.horizon_s:
            self.step()

        # Optional drain-out phase: service all buffered and active incidents
        if self.config.drain_after_horizon:
            drain_deadline = self.config.horizon_s + self.config.max_drain_s
            while self.t < drain_deadline:
                active_enroute = any(a.status in (AgentStatus.ENROUTE, AgentStatus.SERVICING) for a in self.agents.values())
                if not self.buffered_ids and not active_enroute:
                    break
                self.step()

        return self.generate_report()

    def generate_report(self) -> SimulationReport:
        """Computes statistical report and canonical SHA256 cryptographic digest."""
        completed = [inc for inc in self.incidents.values() if inc.status == IncidentStatus.COMPLETED]
        unserved = len(self._all_incidents) - len(completed)

        response_times = [inc.response_time_s for inc in completed if inc.response_time_s is not None]
        mean_resp = float(np.mean(response_times)) if response_times else 0.0

        if completed:
            w_sum = sum(inc.base_weight for inc in completed)
            weighted_resp = sum(inc.response_time_s * inc.base_weight for inc in completed if inc.response_time_s is not None) / max(1e-6, w_sum)
            sla_successes = sum(1 for inc in completed if inc.sla_met)
            sla_rate = float(sla_successes) / float(len(completed))
            sla_ci = wilson_interval(sla_successes, len(completed))
        else:
            weighted_resp = 0.0
            sla_rate = 0.0
            sla_ci = (0.0, 0.0)

        total_energy = sum(a.total_energy_consumed_j for a in self.agents.values())
        mean_q = float(np.mean(self.queue_len_samples)) if self.queue_len_samples else 0.0

        # Canonical deterministic hash payload
        hash_payload = {
            "seed": self.config.seed,
            "horizon_s": self.config.horizon_s,
            "total_ticks": self.tick_count,
            "sim_duration_s": round(self.t, 3),
            "incidents_generated": len(self._all_incidents),
            "incidents_completed": len(completed),
            "incidents_unserved": unserved,
            "mean_response_s": round(mean_resp, 3),
            "weighted_response_s": round(weighted_resp, 3),
            "sla_rate": round(sla_rate, 4),
            "breaches": len(self.breach_log),
            "total_energy_j": round(total_energy, 1),
            "replans": self.replans_count,
            "invariant_violations": self.invariant_violations,
            "outcomes": [
                (inc.id, round(inc.response_time_s, 2) if inc.response_time_s else -1.0, bool(inc.sla_met))
                for inc in sorted(completed, key=lambda x: x.id)
            ],
        }
        log_hash = canonical_sha256(hash_payload)

        return SimulationReport(
            seed=self.config.seed,
            total_ticks=self.tick_count,
            sim_duration_s=self.t,
            incidents_generated=len(self._all_incidents),
            incidents_completed=len(completed),
            incidents_unserved=unserved,
            mean_response_s=mean_resp,
            weighted_response_s=weighted_resp,
            sla_rate=sla_rate,
            sla_wilson_95=sla_ci,
            breaches=len(self.breach_log),
            total_energy_j=total_energy,
            mean_queue_len=mean_q,
            replans=self.replans_count,
            invariant_violations=self.invariant_violations,
            log_sha256=log_hash,
        )
