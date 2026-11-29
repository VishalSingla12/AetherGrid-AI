"""Thread-Safe Live Multi-Agent Simulation Controller & Delta Streaming Protocol (Phase C)."""
from collections import deque
import copy
import math
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Tuple
import numpy as np

from Aether.core.agents import Agent, AgentRole, AgentStatus
from Aether.core.engine import SimulationConfig, SimulationEngine, wilson_interval
from Aether.core.graph import DirectedGraph, TerrainType
from Aether.core.incidents import CATEGORY_SPEC, Incident, IncidentCategory, IncidentStatus
from Aether.core.pricing import CostModelParameters, calculate_edge_cost
from Aether.core.weather import WeatherType
from Aether.ai.dispatchers import GreedyDispatcher, HungarianDispatcher
from Aether.ai.eta_cache import ETACache
from Aether.ai.repositioning import DoubleQLearningPolicy, MEXCLPPolicy, SectorMap

STRATEGY_NAMES: Tuple[str, ...] = (
    "greedy",
    "hungarian",
    "hungarian_mexclp",
    "hungarian_doubleq",
)


def _node_latlon(graph: DirectedGraph, node_id: int) -> Tuple[float, float]:
    node = graph.nodes.get(node_id)
    if node is None:
        return (40.7580, -73.9855)
    lat = node.lat if node.lat is not None else (40.7580 + node.y / 111320.0)
    lon = node.lon if node.lon is not None else (-73.9855 + node.x / 84300.0)
    return (float(lat), float(lon))


def _ensure_charging_hubs(graph: DirectedGraph) -> None:
    chargers = [nid for nid, n in graph.nodes.items() if n.is_charging_station or n.is_depot]
    if len(chargers) >= 2 or not graph.nodes:
        return
    nodes = sorted(graph.nodes.keys())
    hub_indices = sorted({0, len(nodes) // 2, len(nodes) - 1})
    for idx in hub_indices:
        graph.nodes[nodes[idx]].is_charging_station = True


def _build_default_fleet(graph: DirectedGraph, fleet_size: int = 9) -> List[Agent]:
    _ensure_charging_hubs(graph)
    nodes = sorted(graph.nodes.keys())
    if not nodes:
        return []
    role_cycle = [
        AgentRole.AMBULANCE,
        AgentRole.AMBULANCE,
        AgentRole.AMBULANCE,
        AgentRole.FIRE_ENGINE,
        AgentRole.FIRE_ENGINE,
        AgentRole.POLICE,
        AgentRole.POLICE,
        AgentRole.VAN,
        AgentRole.VAN,
    ]
    fleet: List[Agent] = []
    stride = max(1, len(nodes) // max(1, fleet_size))
    for i in range(max(1, int(fleet_size))):
        role = role_cycle[i % len(role_cycle)]
        start_nid = nodes[(i * stride) % len(nodes)]
        fleet.append(Agent(id=i, role=role, current_node=start_nid, battery=1.0))
    return fleet


def _compute_empirical_sector_weights(graph: DirectedGraph, sector_map: SectorMap) -> np.ndarray:
    weights = np.array(
        [float(max(1, len(sector_map.sector_nodes[s]))) for s in range(sector_map.num_sectors)],
        dtype=np.float64,
    )
    # Weight active central/high-connectivity nodes higher as an empirical hotspot prior
    for s in sector_map.active_sectors:
        deg_sum = sum(len(graph.adj.get(nid, {})) for nid in sector_map.sector_nodes[s])
        weights[s] = max(1.0, float(deg_sum))
    return weights


class LiveSimulationController:
    """
    Wraps SimulationEngine for real-time 10 Hz delta streaming, live strategy hot-swap,
    interactive entity inspection, and live scenario disruption injection.
    """

    def __init__(
        self,
        graph: DirectedGraph,
        seed: int = 42,
        strategy: str = "hungarian",
        fleet_size: int = 9,
        horizon_s: float = 3600.0,
        lambda_0_per_hour: float = 24.0,
    ):
        self._lock = threading.RLock()
        self._worker_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._running: bool = False
        self._speed: float = 5.0

        self.graph: DirectedGraph = graph
        self.seed: int = int(seed)
        self.strategy: str = strategy if strategy in STRATEGY_NAMES else "hungarian"
        self.fleet_size: int = int(fleet_size)
        self.horizon_s: float = float(horizon_s)
        self.lambda_0_per_hour: float = float(lambda_0_per_hour)

        self.seq: int = 1
        self.event_log: Deque[str] = deque(maxlen=50)
        # History of (seq, {agent_id: state_sig}, {agent_id: route_tuple})
        self._history: Deque[Tuple[int, Dict[int, Tuple], Dict[int, Tuple[int, ...]]]] = deque(maxlen=30)

        self.eta_cache = ETACache()
        self._sector_map: Optional[SectorMap] = None
        self._policies: Dict[str, Any] = {}
        self.engine: SimulationEngine = self._create_engine()
        self._record_snapshot()

    def _create_engine(self) -> SimulationEngine:
        _ensure_charging_hubs(self.graph)
        self.eta_cache = ETACache()
        self._sector_map = SectorMap(self.graph, rows=4, cols=4)
        emp_weights = _compute_empirical_sector_weights(self.graph, self._sector_map)

        self._policies = {
            "greedy": (GreedyDispatcher(self.eta_cache), None),
            "hungarian": (HungarianDispatcher(self.eta_cache), None),
            "hungarian_mexclp": (
                HungarianDispatcher(self.eta_cache),
                MEXCLPPolicy(
                    self.graph,
                    sector_map=self._sector_map,
                    demand_weights=emp_weights,
                    eta_cache=self.eta_cache,
                ),
            ),
            "hungarian_doubleq": (
                HungarianDispatcher(self.eta_cache),
                DoubleQLearningPolicy(self.graph, sector_map=self._sector_map, training=True),
            ),
        }

        disp_cb, repo_cb = self._policies[self.strategy]
        cfg = SimulationConfig(
            seed=self.seed,
            horizon_s=self.horizon_s,
            lambda_0_per_hour=self.lambda_0_per_hour,
        )
        fleet = _build_default_fleet(self.graph, self.fleet_size)
        return SimulationEngine(
            self.graph,
            config=cfg,
            agents=fleet,
            dispatcher_cb=disp_cb,
            reposition_cb=repo_cb,
        )

    def _agent_latlon(self, agent: Agent) -> Tuple[float, float]:
        if agent.active_edge is not None:
            u, v = agent.active_edge
            lat_u, lon_u = _node_latlon(self.graph, u)
            lat_v, lon_v = _node_latlon(self.graph, v)
            s = max(0.0, min(1.0, float(agent.edge_progress)))
            return (lat_u + s * (lat_v - lat_u), lon_u + s * (lon_v - lon_u))
        return _node_latlon(self.graph, agent.current_node)

    def _agent_payload(self, agent: Agent, include_route: bool = True) -> Dict[str, Any]:
        lat, lon = self._agent_latlon(agent)
        payload: Dict[str, Any] = {
            "id": agent.id,
            "role": agent.role.value,
            "status": agent.status.value,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "node": agent.current_node,
            "edge": list(agent.active_edge) if agent.active_edge is not None else None,
            "progress": round(float(agent.edge_progress), 3),
            "battery": round(float(agent.battery), 4),
            "siren": bool(agent.siren_active),
            "incident_id": agent.assigned_incident_id,
            "target_node": agent.target_node,
        }
        if include_route:
            rem_nodes = agent.route[agent.route_index :] if agent.route else []
            payload["route_coords"] = [
                [round(c[0], 6), round(c[1], 6)]
                for c in (_node_latlon(self.graph, nid) for nid in rem_nodes)
            ]
        return payload

    def _agent_sig(self, agent: Agent) -> Tuple:
        lat, lon = self._agent_latlon(agent)
        return (
            round(lat, 6),
            round(lon, 6),
            agent.status.value,
            round(float(agent.battery), 4),
            agent.assigned_incident_id,
        )

    def _record_snapshot(self) -> None:
        sigs: Dict[int, Tuple] = {}
        routes: Dict[int, Tuple[int, ...]] = {}
        for aid, ag in self.engine.agents.items():
            sigs[aid] = self._agent_sig(ag)
            routes[aid] = tuple(ag.route[ag.route_index :]) if ag.route else ()
        self._history.append((self.seq, sigs, routes))

    def _compute_kpis(self) -> Dict[str, Any]:
        rep = self.engine.generate_report()
        status_counts = {s.value: 0 for s in AgentStatus}
        bat_sum = 0.0
        for ag in self.engine.agents.values():
            status_counts[ag.status.value] += 1
            bat_sum += ag.battery
        mean_bat = bat_sum / max(1, len(self.engine.agents))

        arrived = [
            inc for inc in self.engine.incidents.values()
            if inc.arrival_at_scene_s is not None
        ]
        if arrived:
            resp_times = [inc.response_time_s for inc in arrived if inc.response_time_s is not None]
            mean_resp = float(np.mean(resp_times)) if resp_times else 0.0
            w_sum = sum(inc.base_weight for inc in arrived)
            weighted_resp = (
                sum(inc.response_time_s * inc.base_weight for inc in arrived if inc.response_time_s is not None)
                / max(1e-6, w_sum)
            )
            sla_ok = sum(1 for inc in arrived if inc.sla_met)
            sla_rate = float(sla_ok) / float(len(arrived))
            sla_ci = wilson_interval(sla_ok, len(arrived))
            breaches = len(arrived) - sla_ok
        else:
            mean_resp = 0.0
            weighted_resp = 0.0
            sla_rate = 0.0
            sla_ci = (0.0, 0.0)
            breaches = 0

        return {
            "mean_response_s": round(mean_resp, 2),
            "weighted_response_s": round(weighted_resp, 2),
            "sla_rate": round(sla_rate, 4),
            "sla_wilson_95": [round(sla_ci[0], 4), round(sla_ci[1], 4)],
            "queue_len": len(self.engine.buffered_ids),
            "arrived": len(arrived),
            "completed": rep.incidents_completed,
            "breaches": breaches,
            "mean_battery": round(mean_bat, 4),
            "replans": rep.replans,
            "invariant_violations": rep.invariant_violations,
            "status_counts": status_counts,
            "log_sha256": rep.log_sha256,
        }

    def _active_incidents_payload(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        t_now = float(self.engine.t)
        for inc in sorted(self.engine.incidents.values(), key=lambda x: x.id):
            if inc.arrival_time_s > t_now + 1e-9:
                continue
            if inc.status == IncidentStatus.COMPLETED:
                continue
            lat, lon = _node_latlon(self.graph, inc.node_id)
            out.append({
                "id": inc.id,
                "category": inc.category.value,
                "status": inc.status.value,
                "node": inc.node_id,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "weight": round(float(inc.current_weight), 3),
                "deadline_s": round(float(inc.deadline_s), 1),
                "time_left_s": round(float(inc.deadline_s - t_now), 1),
                "assigned_agent_id": inc.assigned_agent_id,
            })
        return out

    def _heatmap_payload(self) -> List[Dict[str, Any]]:
        pts: List[Tuple[float, Dict[str, Any]]] = []
        for edge in self.graph.get_all_edges():
            if edge.congestion >= 0.15:
                lat_u, lon_u = _node_latlon(self.graph, edge.u)
                lat_v, lon_v = _node_latlon(self.graph, edge.v)
                pts.append((
                    float(edge.congestion),
                    {
                        "lat": round(0.5 * (lat_u + lat_v), 6),
                        "lon": round(0.5 * (lon_u + lon_v), 6),
                        "rho": round(float(edge.congestion), 3),
                        "u": edge.u,
                        "v": edge.v,
                    },
                ))
        pts.sort(key=lambda x: (-x[0], x[1]["u"], x[1]["v"]))
        return [p[1] for p in pts[:250]]

    def get_keyframe(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "type": "keyframe",
                "seq": self.seq,
                "sim_time_s": round(float(self.engine.t), 3),
                "running": self._running,
                "speed": self._speed,
                "strategy": self.strategy,
                "seed": self.seed,
                "weather": {
                    "type": self.engine.weather_mgr.current_weather.name,
                    "multiplier": self.engine.weather_mgr.multiplier,
                },
                "kpis": self._compute_kpis(),
                "agents": [
                    self._agent_payload(ag, include_route=True)
                    for ag in sorted(self.engine.agents.values(), key=lambda a: a.id)
                ],
                "incidents": self._active_incidents_payload(),
                "heatmap_points": self._heatmap_payload(),
                "events": list(self.event_log),
            }

    def get_diff(self, since_seq: int) -> Dict[str, Any]:
        with self._lock:
            oldest_seq = self._history[0][0] if self._history else self.seq
            if since_seq <= 0 or since_seq < oldest_seq or since_seq > self.seq:
                return self.get_keyframe()
            if since_seq == self.seq:
                return {"type": "noop", "seq": self.seq}

            # Locate snapshot at since_seq
            base_sigs: Optional[Dict[int, Tuple]] = None
            base_routes: Optional[Dict[int, Tuple[int, ...]]] = None
            for s, sigs, routes in self._history:
                if s == since_seq:
                    base_sigs = sigs
                    base_routes = routes
                    break
            if base_sigs is None or base_routes is None:
                return self.get_keyframe()

            changed_agents: List[Dict[str, Any]] = []
            for ag in sorted(self.engine.agents.values(), key=lambda a: a.id):
                curr_sig = self._agent_sig(ag)
                curr_route = tuple(ag.route[ag.route_index :]) if ag.route else ()
                route_changed = curr_route != base_routes.get(ag.id)
                if curr_sig != base_sigs.get(ag.id) or route_changed:
                    changed_agents.append(self._agent_payload(ag, include_route=route_changed))

            return {
                "type": "delta",
                "seq": self.seq,
                "base_seq": since_seq,
                "sim_time_s": round(float(self.engine.t), 3),
                "running": self._running,
                "speed": self._speed,
                "strategy": self.strategy,
                "weather": {
                    "type": self.engine.weather_mgr.current_weather.name,
                    "multiplier": self.engine.weather_mgr.multiplier,
                },
                "kpis": self._compute_kpis(),
                "changed_agents": changed_agents,
                "active_incidents": self._active_incidents_payload(),
                "heatmap_points": self._heatmap_payload(),
                "events": list(self.event_log),
            }

    def configure_and_reset(
        self,
        graph: Optional[DirectedGraph] = None,
        seed: int = 42,
        strategy: str = "hungarian",
        fleet_size: int = 9,
        horizon_s: float = 3600.0,
        lambda_0_per_hour: float = 24.0,
    ) -> Dict[str, Any]:
        self.stop()
        with self._lock:
            if graph is not None:
                self.graph = graph
            self.seed = int(seed)
            self.strategy = strategy if strategy in STRATEGY_NAMES else "hungarian"
            self.fleet_size = int(fleet_size)
            self.horizon_s = float(horizon_s)
            self.lambda_0_per_hour = float(lambda_0_per_hour)
            self.event_log.clear()
            self._history.clear()
            self.engine = self._create_engine()
            self.seq += 1
            self.event_log.append(f"[0.0s] Simulation reset (seed={self.seed}, strategy={self.strategy})")
            self._record_snapshot()
            return self.get_keyframe()

    def _run_loop(self) -> None:
        frame_interval = 0.1  # 10 Hz
        accum = 0.0
        last_t = time.perf_counter()
        while not self._stop_event.is_set():
            now = time.perf_counter()
            dt_wall = min(0.25, now - last_t)
            last_t = now
            with self._lock:
                if not self._running:
                    break
                accum += dt_wall * self._speed
                ticks_to_run = int(accum / self.engine.config.dt_s)
                if ticks_to_run > 0:
                    ticks_to_run = min(ticks_to_run, 25)  # cap per frame to keep UI responsive
                    accum -= ticks_to_run * self.engine.config.dt_s
                    for _ in range(ticks_to_run):
                        if self.engine.t >= self.engine.config.horizon_s:
                            self._running = False
                            break
                        self.engine.step()
                    self.seq += 1
                    self._record_snapshot()
            time.sleep(frame_interval)

    def start(self, speed_multiplier: float = 5.0) -> Dict[str, Any]:
        with self._lock:
            self._speed = max(0.5, min(50.0, float(speed_multiplier)))
            if self._running:
                return {"running": True, "speed": self._speed, "seq": self.seq}
            self._running = True
            self._stop_event.clear()
            self._worker_thread = threading.Thread(target=self._run_loop, daemon=True)
            self._worker_thread.start()
            return {"running": True, "speed": self._speed, "seq": self.seq}

    def pause(self) -> Dict[str, Any]:
        with self._lock:
            self._running = False
            self._stop_event.set()
            worker = self._worker_thread
        if worker is not None and worker.is_alive() and threading.current_thread() != worker:
            worker.join(timeout=1.0)
        with self._lock:
            self._worker_thread = None
            return {"running": False, "seq": self.seq}

    def stop(self) -> Dict[str, Any]:
        return self.pause()

    def step_ticks(self, n: int = 1) -> Dict[str, Any]:
        with self._lock:
            for _ in range(max(1, int(n))):
                self.engine.step()
            self.seq += 1
            self._record_snapshot()
            return self.get_keyframe()

    def set_strategy(self, strategy_name: str) -> Dict[str, Any]:
        with self._lock:
            if strategy_name not in STRATEGY_NAMES:
                return {"success": False, "error": f"Unknown strategy: {strategy_name}"}
            self.strategy = strategy_name
            disp_cb, repo_cb = self._policies[strategy_name]
            self.engine.dispatcher_cb = disp_cb
            self.engine.reposition_cb = repo_cb
            self.seq += 1
            self.event_log.append(f"[{self.engine.t:.1f}s] Strategy hot-swapped to {strategy_name}")
            self._record_snapshot()
            return {"success": True, "strategy": self.strategy, "seq": self.seq}

    def set_speed(self, speed_multiplier: float) -> Dict[str, Any]:
        with self._lock:
            self._speed = max(0.5, min(50.0, float(speed_multiplier)))
            return {"success": True, "speed": self._speed}

    def inject_closure(
        self, u: int, v: int, reason: str = "Live Closure", duration_s: float = 600.0
    ) -> Dict[str, Any]:
        with self._lock:
            ok = self.engine.hazard_mgr.inject_edge_closure(
                u, v, reason=reason, duration_seconds=duration_s, bidirectional=True
            )
            self.seq += 1
            if ok:
                self.event_log.append(f"[{self.engine.t:.1f}s] Corridor ({u},{v}) closed: {reason}")
            self._record_snapshot()
            return {"success": ok, "u": u, "v": v, "seq": self.seq}

    def reopen_closure(self, u: int, v: int) -> Dict[str, Any]:
        with self._lock:
            ok = self.engine.hazard_mgr.reopen_edge(u, v, bidirectional=True)
            self.seq += 1
            if ok:
                self.event_log.append(f"[{self.engine.t:.1f}s] Corridor ({u},{v}) reopened")
            self._record_snapshot()
            return {"success": ok, "u": u, "v": v, "seq": self.seq}

    def inject_hazard(
        self, u: int, v: int, penalty_beta: float = 60.0, duration_s: float = 300.0
    ) -> Dict[str, Any]:
        with self._lock:
            ok = self.engine.hazard_mgr.inject_edge_hazard(
                u, v, penalty_beta=penalty_beta, duration_seconds=duration_s, bidirectional=True
            )
            self.seq += 1
            if ok:
                self.event_log.append(f"[{self.engine.t:.1f}s] Hazard injected on ({u},{v}) (+{penalty_beta:.0f}s)")
            self._record_snapshot()
            return {"success": ok, "u": u, "v": v, "penalty_beta": penalty_beta, "seq": self.seq}

    def set_weather(self, weather_type: WeatherType) -> Dict[str, Any]:
        with self._lock:
            self.engine.weather_mgr.set_weather(weather_type)
            self.seq += 1
            self.event_log.append(
                f"[{self.engine.t:.1f}s] Weather changed to {weather_type.name} ({weather_type.multiplier:.2f}x)"
            )
            self._record_snapshot()
            return {
                "success": True,
                "weather": weather_type.name,
                "multiplier": weather_type.multiplier,
                "seq": self.seq,
            }

    def inject_rush_surge(self, extra_calls: int = 4) -> Dict[str, Any]:
        with self._lock:
            nodes = sorted(self.graph.nodes.keys())
            if not nodes:
                return {"success": False, "error": "Empty graph"}
            cats = list(IncidentCategory)
            probs = np.array([CATEGORY_SPEC[c].prob for c in cats], dtype=np.float64)
            probs /= probs.sum()

            next_id = (max(self.engine.incidents.keys()) + 1) if self.engine.incidents else 0
            created_ids: List[int] = []
            for k in range(max(1, int(extra_calls))):
                cat = cats[int(self.engine.rng.marks.choice(len(cats), p=probs))]
                spec = CATEGORY_SPEC[cat]
                nid = int(nodes[int(self.engine.rng.marks.integers(0, len(nodes)))])
                mu_ln = math.log(spec.service_mean_s) - 0.5 * math.log(
                    1.0 + (spec.service_std_s / spec.service_mean_s) ** 2
                )
                sigma_ln = math.sqrt(math.log(1.0 + (spec.service_std_s / spec.service_mean_s) ** 2))
                svc = float(self.engine.rng.service.lognormal(mu_ln, sigma_ln))
                inc = Incident(
                    id=next_id + k,
                    category=cat,
                    node_id=nid,
                    arrival_time_s=self.engine.t,
                    deadline_s=self.engine.t + spec.sla_seconds,
                    earliest_time_s=self.engine.t,
                    base_weight=spec.base_weight,
                    current_weight=spec.base_weight,
                    service_duration_s=svc,
                    status=IncidentStatus.BUFFERED,
                )
                self.engine.incidents[inc.id] = inc
                self.engine._all_incidents.append(inc)
                self.engine._pending_arrival_idx = len(self.engine._all_incidents)
                self.engine.buffered_ids.append(inc.id)
                created_ids.append(inc.id)

            # Raise congestion on primary arteries
            for edge in self.graph.get_all_edges():
                if edge.terrain in (TerrainType.HIGHWAY, TerrainType.ARTERIAL):
                    edge.occupancy = max(edge.occupancy, int(edge.capacity * 1.4))
            self.engine.congestion_mgr.step(dt=1.0)

            self.seq += 1
            self.event_log.append(f"[{self.engine.t:.1f}s] Rush surge: +{len(created_ids)} burst calls")
            self._record_snapshot()
            return {"success": True, "created_incident_ids": created_ids, "seq": self.seq}

    def inspect_entity(self, kind: str, entity_id: str) -> Dict[str, Any]:
        with self._lock:
            if kind == "agent":
                try:
                    aid = int(entity_id)
                except ValueError:
                    return {"success": False, "error": f"Invalid agent id: {entity_id}"}
                ag = self.engine.agents.get(aid)
                if ag is None:
                    return {"success": False, "error": f"Agent {aid} not found"}
                return {
                    "success": True,
                    "kind": "agent",
                    "id": ag.id,
                    "role": ag.role.value,
                    "status": ag.status.value,
                    "battery": round(float(ag.battery), 4),
                    "cargo_kg": round(float(ag.cargo_kg), 2),
                    "current_node": ag.current_node,
                    "active_edge": list(ag.active_edge) if ag.active_edge is not None else None,
                    "edge_progress": round(float(ag.edge_progress), 4),
                    "total_distance_m": round(float(ag.total_distance_m), 2),
                    "total_energy_consumed_j": round(float(ag.total_energy_consumed_j), 1),
                    "assigned_incident_id": ag.assigned_incident_id,
                    "remaining_route": list(ag.route[ag.route_index :]) if ag.route else [],
                }
            elif kind == "edge":
                parts = entity_id.split("_")
                if len(parts) != 2:
                    return {"success": False, "error": f"Invalid edge id (expected u_v): {entity_id}"}
                try:
                    u, v = int(parts[0]), int(parts[1])
                except ValueError:
                    return {"success": False, "error": f"Invalid edge nodes: {entity_id}"}
                edge = self.graph.get_edge(u, v)
                if edge is None:
                    return {"success": False, "error": f"Edge ({u}, {v}) not found"}
                omega = self.engine.weather_mgr.multiplier
                cost_civ = calculate_edge_cost(edge, weather_multiplier=omega, is_siren=False)
                cost_sir = calculate_edge_cost(edge, weather_multiplier=omega, is_siren=True)
                return {
                    "success": True,
                    "kind": "edge",
                    "u": u,
                    "v": v,
                    "cost_s": round(cost_civ, 3) if not math.isinf(cost_civ) else -1.0,
                    "cost_siren_s": round(cost_sir, 3) if not math.isinf(cost_sir) else -1.0,
                    "ell_e": round(float(edge.free_flow_time_seconds), 3),
                    "tau_e": round(float(edge.terrain.multiplier), 3),
                    "rho": round(float(edge.congestion), 4),
                    "occupancy": int(edge.occupancy),
                    "capacity": int(edge.capacity),
                    "omega": round(float(omega), 3),
                    "is_open": bool(edge.is_open and (u, v) not in self.graph.closed_edges),
                    "is_hazard": bool(edge.is_hazard),
                    "hazard_penalty_seconds": round(float(edge.hazard_penalty_seconds), 2),
                    "street_name": edge.street_name or "City Street",
                }
            return {"success": False, "error": f"Unknown entity kind: {kind}"}

    def run_quick_compare(
        self,
        seeds: Optional[List[int]] = None,
        horizon_s: float = 900.0,
    ) -> Dict[str, Any]:
        seed_list = list(seeds) if seeds else [1, 2, 3]
        with self._lock:
            base_graph = copy.deepcopy(self.graph)
            fleet_sz = self.fleet_size
            lam = self.lambda_0_per_hour

        results: Dict[str, Any] = {}
        for strat in STRATEGY_NAMES:
            strat_runs: List[Dict[str, Any]] = []
            for s in seed_list:
                g_copy = copy.deepcopy(base_graph)
                ctl = LiveSimulationController(
                    g_copy,
                    seed=int(s),
                    strategy=strat,
                    fleet_size=fleet_sz,
                    horizon_s=float(horizon_s),
                    lambda_0_per_hour=lam,
                )
                rep = ctl.engine.run()
                strat_runs.append({
                    "seed": int(s),
                    "completed": rep.incidents_completed,
                    "mean_response_s": round(rep.mean_response_s, 2),
                    "weighted_response_s": round(rep.weighted_response_s, 2),
                    "sla_rate": round(rep.sla_rate, 4),
                    "invariant_violations": rep.invariant_violations,
                    "log_sha256": rep.log_sha256,
                })
            mean_resp = float(np.mean([r["mean_response_s"] for r in strat_runs]))
            mean_w_resp = float(np.mean([r["weighted_response_s"] for r in strat_runs]))
            mean_sla = float(np.mean([r["sla_rate"] for r in strat_runs]))
            results[strat] = {
                "mean_response_s": round(mean_resp, 2),
                "weighted_response_s": round(mean_w_resp, 2),
                "sla_rate": round(mean_sla, 4),
                "runs": strat_runs,
            }

        return {
            "seeds": seed_list,
            "horizon_s": float(horizon_s),
            "fleet_size": fleet_sz,
            "strategies": results,
        }
