"""Heterogeneous Fleet, Continuous Kinematics, Guarded FSM and CC-CV Energy Model (Phase A)."""
from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

from .graph import DirectedGraph, EdgeData
from .incidents import IncidentCategory
from .pricing import CostModelParameters, calculate_effective_speed_mps
from .traversal import find_shortest_path


class AgentStatus(Enum):
    IDLE = "idle"
    ENROUTE = "enroute"
    SERVICING = "servicing"
    SEEKING_CHARGER = "seeking_charger"   # drives to charger (battery drains)
    RECHARGING = "recharging"             # docked at charger (battery strictly non-decreasing -> I2)
    RELOCATING = "relocating"             # RL idle repositioning (dispatch-preemptible)


class AgentRole(Enum):
    AMBULANCE = "ambulance"
    FIRE_ENGINE = "fire_engine"
    POLICE = "police"
    VAN = "van"
    DRONE = "drone"


EMERGENCY_ROLES: FrozenSet[AgentRole] = frozenset({
    AgentRole.AMBULANCE,
    AgentRole.FIRE_ENGINE,
    AgentRole.POLICE,
})

ELIGIBLE_ROLES: Dict[IncidentCategory, FrozenSet[AgentRole]] = {
    IncidentCategory.EMERGENCY_MEDICAL: frozenset({AgentRole.AMBULANCE}),
    IncidentCategory.STRUCTURE_FIRE: frozenset({AgentRole.FIRE_ENGINE}),
    IncidentCategory.HAZMAT: frozenset({AgentRole.FIRE_ENGINE}),
    IncidentCategory.POLICE_RESPONSE: frozenset({AgentRole.POLICE}),
    IncidentCategory.PACKAGE_DELIVERY: frozenset({AgentRole.VAN, AgentRole.DRONE}),
}


@dataclass(frozen=True)
class EnergyProfile:
    e_cap_j: float = 2.88e8            # 80 kWh = 288 MJ
    p_idle_w: float = 1500.0           # 1.5 kW auxiliary/HVAC/comms
    p_drive_w_per_mps: float = 1200.0  # tare propulsion power per m/s (~18 kW at 15 m/s)
    p_load_w_per_mps_kg: float = 2.5   # cargo load propulsion sensitivity
    p_charge_w: float = 50000.0        # 50 kW DC fast charger
    taper_soc: float = 0.80            # CC-CV taper start
    low_idle_soc: float = 0.20         # IDLE -> SEEKING_CHARGER
    preempt_soc: float = 0.12          # ENROUTE/RELOCATING -> SEEKING_CHARGER
    ready_soc: float = 0.90            # RECHARGING -> IDLE


@dataclass
class Agent:
    id: int
    role: AgentRole
    current_node: int
    battery: float = 1.0
    status: AgentStatus = AgentStatus.IDLE
    energy: EnergyProfile = field(default_factory=EnergyProfile)
    cargo_kg: float = 0.0
    capacity_kg: float = 100.0

    # Continuous route execution state
    route: List[int] = field(default_factory=list)
    route_index: int = 0
    active_edge: Optional[Tuple[int, int]] = None
    edge_progress: float = 0.0        # s_a in [0.0, 1.0]
    entered_edge_closed_check_ok: bool = True  # tracks grace-exit I1
    planned_rho_snapshot: Dict[Tuple[int, int], float] = field(default_factory=dict)

    # Mission state
    assigned_incident_id: Optional[int] = None
    target_node: Optional[int] = None
    service_remaining_s: float = 0.0
    idle_since_t: float = 0.0
    path_trace: List[int] = field(default_factory=list)
    total_energy_consumed_j: float = 0.0
    total_distance_m: float = 0.0

    @property
    def is_emergency(self) -> bool:
        return self.role in EMERGENCY_ROLES

    @property
    def siren_active(self) -> bool:
        return self.is_emergency and self.status == AgentStatus.ENROUTE

    def can_serve(self, category: IncidentCategory) -> bool:
        return self.role in ELIGIBLE_ROLES[category]

    def is_dispatchable(self, allow_relocation_preempt: bool = True) -> bool:
        if self.battery < self.energy.low_idle_soc:
            return False
        if self.status == AgentStatus.IDLE:
            return True
        if allow_relocation_preempt and self.status == AgentStatus.RELOCATING:
            return True
        return False


def advance_agent_kinematics(
    agent: Agent,
    graph: DirectedGraph,
    dt: float,
    weather_multiplier: float = 1.0,
    params: Optional[CostModelParameters] = None,
    congestion_mgr: Optional[Any] = None,
    edges_entered_collector: Optional[List[Tuple[int, int]]] = None,
) -> int:
    """
    Advances an individual agent by dt seconds under continuous physics,
    energy consumption, and strict Invariant I1 / grace-exit checks.
    Returns number of replans triggered during movement.
    """
    replans = 0

    if agent.status in (AgentStatus.ENROUTE, AgentStatus.SEEKING_CHARGER, AgentStatus.RELOCATING):
        rem_dt = dt
        while rem_dt > 1e-9:
            # If not currently mid-edge, attempt to enter next edge
            if agent.active_edge is None:
                if agent.route_index + 1 >= len(agent.route):
                    # Route complete
                    if agent.route:
                        agent.current_node = agent.route[-1]
                    break

                u = agent.route[agent.route_index]
                v = agent.route[agent.route_index + 1]
                edge = graph.get_edge(u, v)

                # Invariant I1 check before entry: closed edges must NOT be entered
                if edge is None or (not edge.is_open) or ((u, v) in graph.closed_edges):
                    # Replan from current node u to target_node
                    if agent.target_node is not None and agent.target_node in graph.nodes:
                        replan_res = find_shortest_path(
                            graph, u, agent.target_node,
                            weather_multiplier=weather_multiplier, params=params, is_siren=agent.siren_active
                        )
                        replans += 1
                        if replan_res.success and len(replan_res.path) >= 2:
                            agent.route = replan_res.path
                            agent.route_index = 0
                            agent.planned_rho_snapshot = {
                                (replan_res.path[k], replan_res.path[k+1]): graph.get_edge(replan_res.path[k], replan_res.path[k+1]).congestion
                                for k in range(len(replan_res.path) - 1)
                                if graph.get_edge(replan_res.path[k], replan_res.path[k+1])
                            }
                            continue
                        else:
                            # Destination unreachable
                            break
                    else:
                        break

                # Valid open edge: enter edge
                agent.active_edge = (u, v)
                agent.edge_progress = 0.0
                if edges_entered_collector is not None:
                    edges_entered_collector.append((u, v))
                if congestion_mgr is not None:
                    congestion_mgr.update_occupancy(u, v, +1)

            # Agent is traversing active_edge = (u, v)
            u, v = agent.active_edge
            edge = graph.get_edge(u, v)
            if edge is None:
                agent.active_edge = None
                break

            # Calculate physical traversal velocity v_mps
            if agent.role == AgentRole.DRONE:
                v_mps = 18.0 / max(1.0, weather_multiplier)
            else:
                if not edge.is_open or ((u, v) in graph.closed_edges):
                    # Grace-exit: agent entered before closure struck; clear at baseline speed
                    v_mps = max(1.0, edge.max_speed_mps / edge.terrain.multiplier)
                else:
                    v_mps = calculate_effective_speed_mps(
                        edge, weather_multiplier=weather_multiplier, params=params, is_siren=agent.siren_active
                    )
            v_mps = max(0.5, v_mps)

            # Distance remaining to exit edge
            rem_edge_m = max(0.0, (1.0 - agent.edge_progress) * edge.length_meters)
            time_to_exit = rem_edge_m / v_mps

            if rem_dt >= time_to_exit:
                # Agent clears edge to node v during this tick
                dt_step = time_to_exit
                dist_step = rem_edge_m
                p_out = agent.energy.p_idle_w + (agent.energy.p_drive_w_per_mps + agent.energy.p_load_w_per_mps_kg * agent.cargo_kg) * v_mps
                delta_j = p_out * dt_step
                agent.total_energy_consumed_j += delta_j
                agent.battery = max(0.0, min(1.0, agent.battery - (delta_j / agent.energy.e_cap_j)))
                agent.total_distance_m += dist_step

                # Exit edge
                if congestion_mgr is not None:
                    congestion_mgr.update_occupancy(u, v, -1)
                agent.current_node = v
                agent.route_index += 1
                agent.active_edge = None
                agent.edge_progress = 0.0
                agent.path_trace.append(v)
                rem_dt -= dt_step

                # Lazy replan trigger 3 upon reaching node v: max |rho(t) - rho_plan| > 0.15
                if agent.target_node is not None and agent.route_index + 1 < len(agent.route):
                    max_rho_diff = 0.0
                    for k in range(agent.route_index, len(agent.route) - 1):
                        ek = (agent.route[k], agent.route[k + 1])
                        edge_k = graph.get_edge(ek[0], ek[1])
                        if edge_k:
                            cur_rho = edge_k.congestion
                            plan_rho = agent.planned_rho_snapshot.get(ek, cur_rho)
                            max_rho_diff = max(max_rho_diff, abs(cur_rho - plan_rho))

                    if max_rho_diff > 0.15:
                        replan_res = find_shortest_path(
                            graph, v, agent.target_node,
                            weather_multiplier=weather_multiplier, params=params, is_siren=agent.siren_active
                        )
                        replans += 1
                        if replan_res.success and len(replan_res.path) >= 1:
                            agent.route = replan_res.path
                            agent.route_index = 0
                            agent.planned_rho_snapshot = {
                                (replan_res.path[k], replan_res.path[k+1]): graph.get_edge(replan_res.path[k], replan_res.path[k+1]).congestion
                                for k in range(len(replan_res.path) - 1)
                                if graph.get_edge(replan_res.path[k], replan_res.path[k+1])
                            }
            else:
                # Agent advances along active_edge without exiting
                dist_step = v_mps * rem_dt
                agent.edge_progress += dist_step / edge.length_meters
                p_out = agent.energy.p_idle_w + (agent.energy.p_drive_w_per_mps + agent.energy.p_load_w_per_mps_kg * agent.cargo_kg) * v_mps
                delta_j = p_out * rem_dt
                agent.total_energy_consumed_j += delta_j
                agent.battery = max(0.0, min(1.0, agent.battery - (delta_j / agent.energy.e_cap_j)))
                agent.total_distance_m += dist_step
                rem_dt = 0.0

    elif agent.status in (AgentStatus.IDLE, AgentStatus.SERVICING):
        # Auxiliary / idle power consumption
        delta_j = agent.energy.p_idle_w * dt
        agent.total_energy_consumed_j += delta_j
        agent.battery = max(0.0, min(1.0, agent.battery - (delta_j / agent.energy.e_cap_j)))
        if agent.status == AgentStatus.SERVICING:
            agent.service_remaining_s = max(0.0, agent.service_remaining_s - dt)

    elif agent.status == AgentStatus.RECHARGING:
        # CC-CV charging: strictly monotone, non-zero recovery from 0.0
        if agent.battery < agent.energy.taper_soc:
            rate = 1.0
        else:
            rate = max(0.05, (1.0 - agent.battery) / (1.0 - agent.energy.taper_soc))
        delta_soc = (agent.energy.p_charge_w / agent.energy.e_cap_j) * rate * dt
        agent.battery = min(1.0, agent.battery + delta_soc)

    return replans
