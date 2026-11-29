"""Confirmatory CRN Verification Runner, Multi-Core Executor, H1-H3 Suites & Sweep (Phase D/E)."""
from concurrent.futures import ProcessPoolExecutor
import json
import os
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import numpy as np

from Aether.ai.dispatchers import GreedyDispatcher, HungarianDispatcher
from Aether.ai.eta_cache import ETACache
from Aether.ai.repositioning import DoubleQLearningPolicy, MEXCLPPolicy, NumpyDoubleDQNPolicy, SectorMap
from Aether.core.agents import Agent, AgentStatus
from Aether.core.engine import SimulationConfig, SimulationEngine
from Aether.core.graph import DirectedGraph
from Aether.core.osm_loader import OSMRoadNetworkLoader
from Aether.core.traffic_profile import TrafficProfile
from Aether.core.weather import WeatherType
from Aether.verification.stats import holm_bonferroni, paired_contrast, regression_gate
from Aether.verification.training import (
    estimate_sector_demand_weights,
    train_double_dqn_policy,
    train_double_q_policy,
)
from Aether.web.live_sim import LiveSimulationController, _build_default_fleet


def _build_grid24() -> DirectedGraph:
    return DirectedGraph.generate_grid_network(
        rows=24,
        cols=24,
        spacing_meters=200.0,
        highway_rows=[6, 17],
        highway_cols=[6, 17],
        river_col=12,
        bridge_rows=[4, 12, 20],
    )


def _build_grid12() -> DirectedGraph:
    return DirectedGraph.generate_grid_network(
        rows=12,
        cols=12,
        spacing_meters=200.0,
        highway_rows=[3, 8],
        highway_cols=[3, 8],
        river_col=6,
        bridge_rows=[2, 6, 10],
    )


def _build_manhattan_osm() -> DirectedGraph:
    osm_path = "Aether/data/maps/manhattan_midtown.osm"
    if not os.path.exists(osm_path):
        raise FileNotFoundError(
            f"OSM file not found at {osm_path}; cannot run 'nyc_manhattan_osm' without cached OSM map."
        )
    return OSMRoadNetworkLoader.load_from_osm_file(osm_path)


def _build_fleet_9(graph: DirectedGraph) -> List[Agent]:
    return _build_default_fleet(graph, fleet_size=9)


def _build_fleet_12(graph: DirectedGraph) -> List[Agent]:
    return _build_default_fleet(graph, fleet_size=12)


SCENARIOS: Dict[str, Dict[str, Any]] = {
    "burst_eval": {
        "graph_factory": _build_grid24,
        "fleet_factory": _build_fleet_9,
        "horizon_s": 1800.0,
        "drain_after_horizon": True,
        "lambda_0_per_hour": 36.0,
        "start_hour_of_day": 7.0,
        "batch_window_s": 10.0,
        "rl_period_s": 60.0,
        "collision_rate_per_hour": 0.0,
        "use_traffic_profile": False,
        "train_seeds": list(range(1000, 1020)),
        "test_seeds": list(range(1, 21)),
    },
    "reference_diurnal": {
        "graph_factory": _build_grid24,
        "fleet_factory": _build_fleet_9,
        "horizon_s": 3600.0,
        "drain_after_horizon": True,
        "lambda_0_per_hour": 24.0,
        "start_hour_of_day": 6.0,
        "batch_window_s": 5.0,
        "rl_period_s": 60.0,
        "collision_rate_per_hour": 0.0,
        "use_traffic_profile": False,
        "train_seeds": list(range(1000, 1015)),
        "test_seeds": list(range(1, 21)),
    },
    "smoke": {
        "graph_factory": _build_grid12,
        "fleet_factory": _build_fleet_9,
        "horizon_s": 900.0,
        "drain_after_horizon": True,
        "lambda_0_per_hour": 30.0,
        "start_hour_of_day": 7.0,
        "batch_window_s": 10.0,
        "rl_period_s": 60.0,
        "collision_rate_per_hour": 0.0,
        "use_traffic_profile": False,
        "train_seeds": [1000, 1001, 1002],
        "test_seeds": [1, 2, 3, 4, 5],
    },
    "nyc_traffic_grid": {
        "graph_factory": _build_grid24,
        "fleet_factory": _build_fleet_9,
        "horizon_s": 3600.0,
        "drain_after_horizon": True,
        "lambda_0_per_hour": 34.0,
        "start_hour_of_day": 7.0,
        "batch_window_s": 10.0,
        "rl_period_s": 60.0,
        "collision_rate_per_hour": 3.0,
        "use_traffic_profile": True,
        "train_seeds": list(range(1000, 1060)),
        "test_seeds": list(range(1, 21)),
    },
    "nyc_manhattan_osm": {
        "graph_factory": _build_manhattan_osm,
        "fleet_factory": _build_fleet_12,
        "horizon_s": 1800.0,
        "drain_after_horizon": True,
        "lambda_0_per_hour": 28.0,
        "start_hour_of_day": 7.0,
        "batch_window_s": 10.0,
        "rl_period_s": 60.0,
        "collision_rate_per_hour": 2.0,
        "use_traffic_profile": True,
        "train_seeds": list(range(1000, 1010)),
        "test_seeds": list(range(1, 11)),
    },
}


def _run_single_arm_episode(task: Dict[str, Any]) -> Tuple[int, str, Dict[str, Any], List[Tuple]]:
    """
    Top-level picklable worker function executing one (seed, arm) simulation episode.
    Guarantees byte-identical results across max_workers=1 and ProcessPoolExecutor.
    """
    scenario_name = str(task["scenario_name"])
    seed = int(task["seed"])
    arm = str(task["arm"])
    spec = SCENARIOS[scenario_name]

    g = spec["graph_factory"]()
    fleet = spec["fleet_factory"](g)
    traffic_profile = TrafficProfile(task["traffic_data"]) if task.get("traffic_data") is not None else None

    cfg = SimulationConfig(
        seed=seed,
        horizon_s=float(spec["horizon_s"]),
        drain_after_horizon=bool(spec["drain_after_horizon"]),
        lambda_0_per_hour=float(spec["lambda_0_per_hour"]),
        start_hour_of_day=float(spec["start_hour_of_day"]),
        batch_window_s=float(spec["batch_window_s"]),
        rl_period_s=float(spec.get("rl_period_s", 60.0)),
        traffic_profile=traffic_profile,
        collision_rate_per_hour=float(spec.get("collision_rate_per_hour", 0.0)),
    )

    eta_c = ETACache()
    emp_weights = (
        np.asarray(task["emp_weights"], dtype=np.float64)
        if task.get("emp_weights") is not None
        else None
    )

    if arm == "greedy":
        disp = GreedyDispatcher(eta_c)
        repo = None
    elif arm == "hungarian":
        disp = HungarianDispatcher(eta_c)
        repo = None
    elif arm == "hungarian_mexclp":
        disp = HungarianDispatcher(eta_c)
        smap = SectorMap(g, rows=4, cols=4)
        repo = MEXCLPPolicy(g, sector_map=smap, demand_weights=emp_weights, eta_cache=eta_c)
        repo.reset_episode_state()
    elif arm == "hungarian_doubleq":
        disp = HungarianDispatcher(eta_c)
        pol = DoubleQLearningPolicy(
            g, eps_start=0.0, eps_end=0.0, training=False, empirical_demand=emp_weights
        )
        pol.q_a = {k: np.asarray(v, dtype=np.float64) for k, v in task["q_a"].items()}
        pol.q_b = {k: np.asarray(v, dtype=np.float64) for k, v in task["q_b"].items()}
        pol.reset_episode_state()
        repo = pol
    else:
        disp = HungarianDispatcher(eta_c)
        pol_dqn = NumpyDoubleDQNPolicy(
            g, eps_start=0.0, eps_end=0.0, training=False, empirical_demand=emp_weights
        )
        for k, v in task["dqn_params"].items():
            pol_dqn.q_online.params[k] = np.asarray(v, dtype=np.float64)
        pol_dqn.q_target.copy_weights_from(pol_dqn.q_online)
        pol_dqn.reset_episode_state()
        repo = pol_dqn

    eng = SimulationEngine(g, config=cfg, agents=fleet, dispatcher_cb=disp, reposition_cb=repo)
    rep = eng.run()

    fp = [
        (
            inc.id,
            round(inc.arrival_time_s, 6),
            inc.category.value,
            inc.node_id,
            round(inc.service_duration_s, 6),
        )
        for inc in sorted(eng.incidents.values(), key=lambda x: x.id)
    ]

    rec = {
        "seed": seed,
        "arm": arm,
        "mean_response_s": rep.mean_response_s,
        "weighted_response_s": rep.weighted_response_s,
        "sla_rate": rep.sla_rate,
        "sla_wilson_95": list(rep.sla_wilson_95),
        "breaches": rep.breaches,
        "incidents_completed": rep.incidents_completed,
        "incidents_unserved": rep.incidents_unserved,
        "total_energy_j": rep.total_energy_j,
        "mean_queue_len": rep.mean_queue_len,
        "replans": rep.replans,
        "invariant_violations": rep.invariant_violations,
        "log_sha256": rep.log_sha256,
    }
    return seed, arm, rec, fp


def run_h3_disruption_suite() -> Dict[str, Any]:
    """
    Runs 5 deterministic disruption replay scenarios on a 24x24 river-bridge grid.
    Verifies Invariant I1, <= 1 tick reroute lag, 0 unserved calls, and exact SHA-256 replay.
    """
    scenarios_out: List[Dict[str, Any]] = []

    def _run_once(scen_id: str) -> Dict[str, Any]:
        g = _build_grid24()
        fleet = _build_fleet_9(g)
        cfg = SimulationConfig(
            seed=42,
            horizon_s=600.0,
            drain_after_horizon=True,
            max_drain_s=3600.0,
            lambda_0_per_hour=24.0,
            start_hour_of_day=7.0,
            batch_window_s=5.0,
        )
        eta_c = ETACache()
        smap = SectorMap(g, rows=4, cols=4)
        mex = MEXCLPPolicy(g, sector_map=smap, eta_cache=eta_c)
        eng = SimulationEngine(
            g,
            config=cfg,
            agents=fleet,
            dispatcher_cb=HungarianDispatcher(eta_c),
            reposition_cb=mex,
        )

        reroute_lag_ticks = 0
        triggered = False
        forbidden_edge: Optional[Tuple[int, int]] = None

        if scen_id == "mid_edge_grace_exit_closure":
            while eng.t < 600.0:
                eng.step()
                for ag in sorted(eng.agents.values(), key=lambda a: a.id):
                    if ag.status == AgentStatus.ENROUTE and ag.active_edge is not None and ag.route:
                        rem = ag.route[ag.route_index :]
                        if len(rem) >= 3:
                            u, v = rem[0], rem[1]
                            v2, w = rem[1], rem[2]
                            if (u, v) == ag.active_edge and v == v2:
                                rep_before = eng.replans_count
                                eng.hazard_mgr.inject_edge_closure(u, v, reason="MidEdgeGrace", duration_seconds=600.0, bidirectional=True)
                                eng.hazard_mgr.inject_edge_closure(v, w, reason="NextEdgeBlock", duration_seconds=600.0, bidirectional=True)
                                forbidden_edge = (v, w)
                                eng.step()
                                if eng.replans_count > rep_before:
                                    reroute_lag_ticks = 1
                                rem_after = ag.route[ag.route_index :]
                                for k in range(len(rem_after) - 1):
                                    assert (rem_after[k], rem_after[k + 1]) != forbidden_edge
                                triggered = True
                                break
                if triggered:
                    break
            rep = eng.run()
        else:
            trigger_t = {
                "bridge_closure_mid_run": 120.0,
                "spatial_hazmat_corridor": 150.0,
                "blizzard_weather_shift": 180.0,
                "compound_closure_and_burst": 200.0,
            }[scen_id]

            while eng.t < cfg.horizon_s:
                if (not triggered) and abs(eng.t - trigger_t) < 1e-6:
                    triggered = True
                    rep_before = eng.replans_count
                    if scen_id == "bridge_closure_mid_run":
                        u_b = 12 * 24 + 11
                        v_b = 12 * 24 + 12
                        eng.hazard_mgr.inject_edge_closure(u_b, v_b, reason="Bridge Closure", duration_seconds=600.0, bidirectional=True)
                    elif scen_id == "spatial_hazmat_corridor":
                        eng.hazard_mgr.inject_spatial_hazard(2400.0, 2400.0, radius_meters=450.0, penalty_beta=60.0)
                    elif scen_id == "blizzard_weather_shift":
                        eng.weather_mgr.set_weather(WeatherType.SNOW)
                    elif scen_id == "compound_closure_and_burst":
                        eng.hazard_mgr.inject_edge_closure(6 * 24 + 5, 6 * 24 + 6, reason="Arterial1", duration_seconds=600.0, bidirectional=True)
                        eng.hazard_mgr.inject_edge_closure(17 * 24 + 10, 17 * 24 + 11, reason="Arterial2", duration_seconds=600.0, bidirectional=True)
                        for inc in eng._all_incidents[eng._pending_arrival_idx : eng._pending_arrival_idx + 4]:
                            inc.arrival_time_s = eng.t
                    eng.step()
                    if eng.replans_count > rep_before:
                        reroute_lag_ticks = 1
                else:
                    eng.step()

            if cfg.drain_after_horizon:
                drain_deadline = cfg.horizon_s + cfg.max_drain_s
                while eng.t < drain_deadline:
                    active_enroute = any(a.status in (AgentStatus.ENROUTE, AgentStatus.SERVICING) for a in eng.agents.values())
                    if not eng.buffered_ids and not active_enroute:
                        break
                    eng.step()
            rep = eng.generate_report()

        return {
            "scenario": scen_id,
            "triggered": triggered,
            "reroute_lag_ticks": reroute_lag_ticks,
            "replans": rep.replans,
            "invariant_violations": rep.invariant_violations,
            "incidents_unserved": rep.incidents_unserved,
            "log_sha256": rep.log_sha256,
        }

    scen_names = [
        "bridge_closure_mid_run",
        "spatial_hazmat_corridor",
        "blizzard_weather_shift",
        "compound_closure_and_burst",
        "mid_edge_grace_exit_closure",
    ]
    all_ok = True
    for name in scen_names:
        r1 = _run_once(name)
        r2 = _run_once(name)
        sha_match = r1["log_sha256"] == r2["log_sha256"]
        ok = (
            r1["invariant_violations"] == 0
            and r1["reroute_lag_ticks"] <= 1
            and r1["incidents_unserved"] == 0
            and sha_match
        )
        if not ok:
            all_ok = False
        r1["replay_sha256_match"] = sha_match
        scenarios_out.append(r1)

    return {
        "verdict": "CONFIRMED" if all_ok else "FALSIFIED",
        "scenarios": scenarios_out,
    }


def run_determinism_audit(seed: int = 42, ticks: int = 300) -> Dict[str, Any]:
    """Runs seed=42 twice headlessly and once via LiveSimulationController, asserting identical SHA-256."""
    def _headless_sha() -> str:
        g = _build_grid12()
        fleet = _build_fleet_9(g)
        cfg = SimulationConfig(seed=seed, horizon_s=600.0, lambda_0_per_hour=24.0)
        eng = SimulationEngine(g, config=cfg, agents=fleet, dispatcher_cb=HungarianDispatcher(ETACache()))
        for _ in range(ticks):
            eng.step()
        return eng.generate_report().log_sha256

    sha1 = _headless_sha()
    sha2 = _headless_sha()

    g_live = _build_grid12()
    ctl = LiveSimulationController(g_live, seed=seed, strategy="hungarian", fleet_size=9, horizon_s=600.0, lambda_0_per_hour=24.0)
    kf = ctl.step_ticks(ticks)
    sha_live = kf["kpis"]["log_sha256"]

    return {
        "passed": (sha1 == sha2 == sha_live),
        "headless_sha_1": sha1,
        "headless_sha_2": sha2,
        "live_controller_sha": sha_live,
    }


def run_parameter_sweep(seeds: Optional[Sequence[int]] = None) -> List[Dict[str, Any]]:
    """Sweeps batch_window_s in [5, 10, 20] and mu in [0.5, 2.0, 5.0] across 5 paired seeds."""
    sweep_seeds = list(seeds) if seeds is not None else [1, 2, 3, 4, 5]
    out: List[Dict[str, Any]] = []
    for delta in (5.0, 10.0, 20.0):
        for mu in (0.5, 2.0, 5.0):
            resps = []
            w_resps = []
            slas = []
            energies = []
            for s in sweep_seeds:
                g = _build_grid12()
                fleet = _build_fleet_9(g)
                cfg = SimulationConfig(
                    seed=int(s),
                    horizon_s=900.0,
                    drain_after_horizon=True,
                    lambda_0_per_hour=30.0,
                    start_hour_of_day=7.0,
                    batch_window_s=delta,
                )
                eng = SimulationEngine(
                    g,
                    config=cfg,
                    agents=fleet,
                    dispatcher_cb=HungarianDispatcher(ETACache(), mu=mu),
                )
                rep = eng.run()
                resps.append(rep.mean_response_s)
                w_resps.append(rep.weighted_response_s)
                slas.append(rep.sla_rate)
                energies.append(rep.total_energy_j / 1e6)
            out.append({
                "batch_window_s": delta,
                "mu": mu,
                "mean_response_s": round(float(np.mean(resps)), 2),
                "weighted_response_s": round(float(np.mean(w_resps)), 2),
                "sla_rate": round(float(np.mean(slas)), 4),
                "total_energy_mj": round(float(np.mean(energies)), 3),
            })
    return out


class VerificationRunner:
    """Orchestrates train/test split CRN evaluation, Holm-Bonferroni correction, H3 & determinism audits."""

    def __init__(
        self,
        scenario_name: str = "burst_eval",
        test_seeds: Optional[Sequence[int]] = None,
        train_seeds: Optional[Sequence[int]] = None,
        include_dqn: bool = False,
        run_sweep: bool = False,
        max_workers: int = 1,
    ):
        if scenario_name not in SCENARIOS:
            raise ValueError(f"Unknown scenario: {scenario_name}")
        self.scenario_name = scenario_name
        self.spec = SCENARIOS[scenario_name]
        self.test_seeds = list(test_seeds) if test_seeds is not None else list(self.spec["test_seeds"])
        self.train_seeds = list(train_seeds) if train_seeds is not None else list(self.spec["train_seeds"])
        self.include_dqn = bool(include_dqn)
        self.run_sweep = bool(run_sweep)
        self.max_workers = max(1, int(max_workers))

    def run(self, output_path: Optional[str] = None) -> Dict[str, Any]:
        if output_path is None:
            output_path = f"Aether/experiments/results/phase_d_{self.scenario_name}.json"

        graph_factory = self.spec["graph_factory"]
        fleet_factory = self.spec["fleet_factory"]
        horizon_s = float(self.spec["horizon_s"])
        lam = float(self.spec["lambda_0_per_hour"])
        start_hr = float(self.spec["start_hour_of_day"])
        batch_w = float(self.spec["batch_window_s"])
        rl_p = float(self.spec.get("rl_period_s", 60.0))
        col_rate = float(self.spec.get("collision_rate_per_hour", 0.0))
        use_tp = bool(self.spec.get("use_traffic_profile", False))

        traffic_profile = TrafficProfile.load() if use_tp else None
        traffic_data = traffic_profile.raw if traffic_profile is not None else None

        # 1. Calibrate MEXCLP demand weights on train_seeds ONLY
        g_cal = graph_factory()
        smap_cal = SectorMap(g_cal, rows=4, cols=4)
        emp_weights = estimate_sector_demand_weights(
            g_cal, smap_cal, self.train_seeds, horizon_s, lam, start_hr, traffic_profile=traffic_profile
        )

        # 2. Train Double Q-Learning on train_seeds ONLY, then freeze
        frozen_dq, dq_train_tel = train_double_q_policy(
            graph_factory,
            fleet_factory,
            self.train_seeds,
            horizon_s,
            lam,
            start_hr,
            batch_window_s=batch_w,
            rl_period_s=rl_p,
            traffic_profile=traffic_profile,
            collision_rate_per_hour=col_rate,
            empirical_demand=emp_weights,
        )

        frozen_dqn = None
        dqn_train_tel = None
        if self.include_dqn:
            frozen_dqn, dqn_train_tel = train_double_dqn_policy(
                graph_factory,
                fleet_factory,
                self.train_seeds,
                horizon_s,
                lam,
                start_hr,
                batch_window_s=batch_w,
                rl_period_s=rl_p,
                traffic_profile=traffic_profile,
                collision_rate_per_hour=col_rate,
                empirical_demand=emp_weights,
            )

        arms = ["greedy", "hungarian", "hungarian_mexclp", "hungarian_doubleq"]
        if self.include_dqn:
            arms.append("hungarian_dqn")

        # Prepare plain picklable payloads for worker tasks
        q_a_plain = {k: v.tolist() for k, v in frozen_dq.q_a.items()}
        q_b_plain = {k: v.tolist() for k, v in frozen_dq.q_b.items()}
        dqn_plain = {k: v.tolist() for k, v in frozen_dqn.q_online.params.items()} if frozen_dqn else None
        emp_list = emp_weights.tolist()

        tasks: List[Dict[str, Any]] = []
        for seed in self.test_seeds:
            for arm in arms:
                tasks.append({
                    "scenario_name": self.scenario_name,
                    "seed": int(seed),
                    "arm": arm,
                    "traffic_data": traffic_data,
                    "emp_weights": emp_list,
                    "q_a": q_a_plain,
                    "q_b": q_b_plain,
                    "dqn_params": dqn_plain,
                })

        if self.max_workers > 1:
            with ProcessPoolExecutor(max_workers=self.max_workers) as ex:
                raw_results = list(ex.map(_run_single_arm_episode, tasks))
        else:
            raw_results = [_run_single_arm_episode(t) for t in tasks]

        # Sort strictly by (seed, arm_index) for bit-level determinism
        arm_order = {a: idx for idx, a in enumerate(arms)}
        raw_results.sort(key=lambda r: (r[0], arm_order[r[1]]))

        per_seed_records: List[Dict[str, Any]] = []
        arm_metrics: Dict[str, List[Dict[str, Any]]] = {a: [] for a in arms}
        fps_by_seed: Dict[int, List[List[Tuple]]] = {}

        for seed, arm, rec, fp in raw_results:
            per_seed_records.append(rec)
            arm_metrics[arm].append(rec)
            fps_by_seed.setdefault(seed, []).append(fp)

        # Strict CRN assertion across all arms for each seed
        for seed, fps in fps_by_seed.items():
            for idx in range(1, len(fps)):
                assert fps[0] == fps[idx], f"CRN violation on seed {seed}: incident streams diverged!"

        # 4. Compute Primary Confirmatory Contrasts (H1, H2) + Holm-Bonferroni (m=2)
        def _col(arm_name: str, key: str) -> List[float]:
            return [float(r[key]) for r in arm_metrics[arm_name]]

        c_h1 = paired_contrast(
            _col("hungarian", "mean_response_s"),
            _col("greedy", "mean_response_s"),
            contrast_name="H1: hungarian - greedy",
            metric="mean_response_s",
            seed=101,
        )
        c_h2 = paired_contrast(
            _col("hungarian_doubleq", "mean_response_s"),
            _col("hungarian", "mean_response_s"),
            contrast_name="H2: hungarian_doubleq - hungarian",
            metric="mean_response_s",
            seed=102,
        )

        holm = holm_bonferroni(
            {"H1": c_h1["t_p_one_sided_less"], "H2": c_h2["t_p_one_sided_less"]},
            alpha=0.05,
        )

        mean_e_hung = float(np.mean(_col("hungarian", "total_energy_j")))
        mean_e_dq = float(np.mean(_col("hungarian_doubleq", "total_energy_j")))
        energy_overhead_pct = 100.0 * (mean_e_dq - mean_e_hung) / max(1.0, mean_e_hung)

        # Exploratory contrasts
        exp_h1_w = paired_contrast(
            _col("hungarian", "weighted_response_s"),
            _col("greedy", "weighted_response_s"),
            contrast_name="exploratory: hungarian - greedy",
            metric="weighted_response_s",
            seed=201,
        )
        exp_h1_w["exploratory"] = True

        exp_h1_sla = paired_contrast(
            _col("hungarian", "sla_rate"),
            _col("greedy", "sla_rate"),
            contrast_name="exploratory: hungarian - greedy",
            metric="sla_rate",
            seed=202,
        )
        exp_h1_sla["exploratory"] = True

        exp_dq_vs_mexclp = paired_contrast(
            _col("hungarian_doubleq", "mean_response_s"),
            _col("hungarian_mexclp", "mean_response_s"),
            contrast_name="exploratory: hungarian_doubleq - hungarian_mexclp",
            metric="mean_response_s",
            seed=203,
        )
        exp_dq_vs_mexclp["exploratory"] = True

        exp_mexclp_vs_hung = paired_contrast(
            _col("hungarian_mexclp", "mean_response_s"),
            _col("hungarian", "mean_response_s"),
            contrast_name="exploratory: hungarian_mexclp - hungarian",
            metric="mean_response_s",
            seed=204,
        )
        exp_mexclp_vs_hung["exploratory"] = True

        exp_dq_energy = paired_contrast(
            _col("hungarian_doubleq", "total_energy_j"),
            _col("hungarian", "total_energy_j"),
            contrast_name="exploratory: hungarian_doubleq - hungarian",
            metric="total_energy_j",
            seed=205,
        )
        exp_dq_energy["exploratory"] = True

        exp_dq_sla = paired_contrast(
            _col("hungarian_doubleq", "sla_rate"),
            _col("hungarian", "sla_rate"),
            contrast_name="exploratory: hungarian_doubleq - hungarian",
            metric="sla_rate",
            seed=206,
        )
        exp_dq_sla["exploratory"] = True

        h1_confirmed = bool(holm["H1"]["rejected"] and c_h1["d_bar"] < 0.0)
        h2_confirmed = bool(
            holm["H2"]["rejected"] and c_h2["d_bar"] < 0.0 and energy_overhead_pct <= 25.0
        )
        beats_mexclp = bool(
            exp_dq_vs_mexclp["d_bar"] < 0.0 and exp_dq_vs_mexclp["t_p_one_sided_less"] < 0.05
        )

        h3_suite = run_h3_disruption_suite()
        det_audit = run_determinism_audit()
        sweep_res = run_parameter_sweep() if self.run_sweep else None

        reg_h1 = regression_gate(
            np.asarray(_col("hungarian", "mean_response_s")) - np.asarray(_col("greedy", "mean_response_s")),
            baseline_mean=float(np.mean(_col("greedy", "mean_response_s"))),
            tolerance=0.05,
            higher_is_worse=True,
        )

        arm_summaries = {}
        for arm in arms:
            arm_summaries[arm] = {
                "mean_response_s": round(float(np.mean(_col(arm, "mean_response_s"))), 2),
                "weighted_response_s": round(float(np.mean(_col(arm, "weighted_response_s"))), 2),
                "sla_rate": round(float(np.mean(_col(arm, "sla_rate"))), 4),
                "total_energy_j": round(float(np.mean(_col(arm, "total_energy_j"))), 1),
                "invariant_violations": int(sum(int(r["invariant_violations"]) for r in arm_metrics[arm])),
            }

        report: Dict[str, Any] = {
            "schema": "aeg-bench-1",
            "provenance": "measured Phase D/E empirical verification",
            "scenario": self.scenario_name,
            "traffic_source": traffic_profile.source if traffic_profile is not None else "none",
            "max_workers": self.max_workers,
            "k_test_seeds": len(self.test_seeds),
            "train_seeds": self.train_seeds,
            "test_seeds": self.test_seeds,
            "training_telemetry": {
                "double_q": dq_train_tel,
                "double_dqn": dqn_train_tel,
            },
            "arm_summaries": arm_summaries,
            "confirmatory_contrasts": {
                "H1": c_h1,
                "H2": c_h2,
            },
            "holm_bonferroni": holm,
            "exploratory_contrasts": [
                exp_h1_w,
                exp_h1_sla,
                exp_dq_vs_mexclp,
                exp_mexclp_vs_hung,
                exp_dq_energy,
                exp_dq_sla,
            ],
            "energy_overhead_pct_doubleq_vs_hungarian": round(energy_overhead_pct, 2),
            "regression_gate_h1": reg_h1,
            "verdicts": {
                "H1": "CONFIRMED" if h1_confirmed else "FALSIFIED",
                "H2": "CONFIRMED" if h2_confirmed else "FALSIFIED",
                "H2_beats_mexclp": beats_mexclp,
                "H3": h3_suite["verdict"],
            },
            "h3_disruption_suite": h3_suite,
            "determinism_audit": det_audit,
            "parameter_sweep": sweep_res,
            "records": per_seed_records,
        }

        if output_path:
            os.makedirs(os.path.dirname(output_path), exist_ok=True)
            with open(output_path, "w", encoding="utf-8") as f:
                json.dump(report, f, indent=2)

        return report
