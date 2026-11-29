"""Disjoint Train/Test Calibration for MEXCLP, Double Q-Learning, and Double DQN (Phase D/E)."""
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import numpy as np

from Aether.ai.dispatchers import HungarianDispatcher
from Aether.ai.eta_cache import ETACache
from Aether.ai.repositioning import DoubleQLearningPolicy, NumpyDoubleDQNPolicy, SectorMap
from Aether.core.agents import Agent
from Aether.core.engine import SimulationConfig, SimulationEngine
from Aether.core.graph import DirectedGraph
from Aether.core.incidents import NHPPIncidentGenerator
from Aether.core.rng import DeterministicRNG


def _build_sector_nodes(graph: DirectedGraph) -> Dict[int, List[int]]:
    smap = SectorMap(graph, rows=4, cols=4)
    return smap.sector_nodes


def estimate_sector_demand_weights(
    graph: DirectedGraph,
    sector_map: SectorMap,
    train_seeds: Sequence[int],
    horizon_s: float,
    lambda_0_per_hour: float,
    start_hour_of_day: float,
    traffic_profile: Optional[Any] = None,
) -> np.ndarray:
    """
    Tallies NHPP incident arrivals across train_seeds ONLY (with +0.1 Laplace smoothing)
    and returns normalized sector demand weights for MEXCLPPolicy.
    """
    counts = np.full(sector_map.num_sectors, 0.1, dtype=np.float64)
    for seed in train_seeds:
        rng = DeterministicRNG.from_seed(int(seed))
        gen = NHPPIncidentGenerator(
            graph,
            rng,
            lambda_0_per_hour=lambda_0_per_hour,
            start_hour_of_day=start_hour_of_day,
            traffic_profile=traffic_profile,
            sector_nodes=sector_map.sector_nodes if traffic_profile is not None else None,
        )
        for inc in gen.generate_all(horizon_s):
            sec = sector_map.sector_of_node(inc.node_id)
            counts[sec] += inc.base_weight
    return counts / max(1e-9, float(np.sum(counts)))


def train_double_q_policy(
    graph_factory: Callable[[], DirectedGraph],
    fleet_factory: Callable[[DirectedGraph], List[Agent]],
    train_seeds: Sequence[int],
    horizon_s: float,
    lambda_0_per_hour: float,
    start_hour_of_day: float,
    batch_window_s: float = 10.0,
    rl_period_s: float = 60.0,
    traffic_profile: Optional[Any] = None,
    collision_rate_per_hour: float = 0.0,
    empirical_demand: Optional[np.ndarray] = None,
) -> Tuple[DoubleQLearningPolicy, Dict[str, Any]]:
    """
    Trains a single DoubleQLearningPolicy across train_seeds, then freezes it
    (training=False, epsilon=0.0) for strictly zero-mutation held-out evaluation.
    """
    base_graph = graph_factory()
    # 80% of expected training decisions -> final 20% at eps_end=0.05 for polish
    eps_decay = max(300, int(0.8 * len(train_seeds) * (horizon_s / max(1.0, rl_period_s)) * 4))
    policy = DoubleQLearningPolicy(
        base_graph,
        eps_start=1.0,
        eps_end=0.05,
        eps_decay_steps=eps_decay,
        training=True,
        empirical_demand=empirical_demand,
    )

    td_early: List[float] = []
    td_late: List[float] = []
    n_train = len(train_seeds)

    for idx, seed in enumerate(train_seeds):
        g_ep = graph_factory()
        fleet_ep = fleet_factory(g_ep)
        policy.graph = g_ep
        policy.fallback_policy.graph = g_ep
        policy.reset_episode_state()

        cfg = SimulationConfig(
            seed=int(seed),
            horizon_s=float(horizon_s),
            drain_after_horizon=False,
            lambda_0_per_hour=float(lambda_0_per_hour),
            start_hour_of_day=float(start_hour_of_day),
            batch_window_s=float(batch_window_s),
            rl_period_s=float(rl_period_s),
            traffic_profile=traffic_profile,
            collision_rate_per_hour=float(collision_rate_per_hour),
        )
        eng = SimulationEngine(
            g_ep,
            config=cfg,
            agents=fleet_ep,
            dispatcher_cb=HungarianDispatcher(ETACache(), assert_dual_certificate=False, assert_dominates_greedy=False),
            reposition_cb=policy,
        )
        eng.run()

        if policy._td_history:
            ep_td = float(np.mean(list(policy._td_history)))
            if idx < max(1, n_train // 3):
                td_early.append(ep_td)
            elif idx >= (2 * n_train) // 3:
                td_late.append(ep_td)

    # Freeze learned policy
    policy.training = False
    policy.epsilon = 0.0
    policy.reset_episode_state()

    telemetry = {
        "train_seeds": [int(s) for s in train_seeds],
        "total_updates": int(sum(policy.visits.values())),
        "states_visited": int(len(policy.q_a)),
        "mean_abs_td_early": float(np.mean(td_early)) if td_early else 0.0,
        "mean_abs_td_late": float(np.mean(td_late)) if td_late else 0.0,
        "fallback_triggered": bool(policy.fallback_triggered),
    }
    return policy, telemetry


def train_double_dqn_policy(
    graph_factory: Callable[[], DirectedGraph],
    fleet_factory: Callable[[DirectedGraph], List[Agent]],
    train_seeds: Sequence[int],
    horizon_s: float,
    lambda_0_per_hour: float,
    start_hour_of_day: float,
    batch_window_s: float = 10.0,
    rl_period_s: float = 60.0,
    init_seed: int = 42,
    traffic_profile: Optional[Any] = None,
    collision_rate_per_hour: float = 0.0,
    empirical_demand: Optional[np.ndarray] = None,
) -> Tuple[NumpyDoubleDQNPolicy, Dict[str, Any]]:
    """
    Trains a NumpyDoubleDQNPolicy across train_seeds, then freezes it
    (training=False, epsilon=0.0) for held-out evaluation.
    """
    base_graph = graph_factory()
    eps_decay = max(300, int(0.8 * len(train_seeds) * (horizon_s / max(1.0, rl_period_s)) * 4))
    policy = NumpyDoubleDQNPolicy(
        base_graph,
        eps_start=1.0,
        eps_end=0.05,
        eps_decay_steps=eps_decay,
        training=True,
        init_seed=init_seed,
        empirical_demand=empirical_demand,
    )

    loss_early: List[float] = []
    loss_late: List[float] = []
    n_train = len(train_seeds)

    for idx, seed in enumerate(train_seeds):
        g_ep = graph_factory()
        fleet_ep = fleet_factory(g_ep)
        policy.graph = g_ep
        policy.fallback_policy.graph = g_ep
        policy.reset_episode_state()

        cfg = SimulationConfig(
            seed=int(seed),
            horizon_s=float(horizon_s),
            drain_after_horizon=False,
            lambda_0_per_hour=float(lambda_0_per_hour),
            start_hour_of_day=float(start_hour_of_day),
            batch_window_s=float(batch_window_s),
            rl_period_s=float(rl_period_s),
            traffic_profile=traffic_profile,
            collision_rate_per_hour=float(collision_rate_per_hour),
        )
        eng = SimulationEngine(
            g_ep,
            config=cfg,
            agents=fleet_ep,
            dispatcher_cb=HungarianDispatcher(ETACache(), assert_dual_certificate=False, assert_dominates_greedy=False),
            reposition_cb=policy,
        )
        eng.run()

        if policy._loss_history:
            ep_loss = float(np.mean(list(policy._loss_history)))
            if idx < max(1, n_train // 3):
                loss_early.append(ep_loss)
            elif idx >= (2 * n_train) // 3:
                loss_late.append(ep_loss)

    policy.training = False
    policy.epsilon = 0.0
    policy.reset_episode_state()

    telemetry = {
        "train_seeds": [int(s) for s in train_seeds],
        "grad_steps": int(policy.grad_steps),
        "target_syncs": int(policy.target_syncs),
        "mean_loss_early": float(np.mean(loss_early)) if loss_early else 0.0,
        "mean_loss_late": float(np.mean(loss_late)) if loss_late else 0.0,
        "fallback_triggered": bool(policy.fallback_triggered),
    }
    return policy, telemetry
