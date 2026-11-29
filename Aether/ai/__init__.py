"""AetherGrid-AI Phase B Algorithmic Suite (ETACache, HPA*, Dispatchers, VRPTW, Repositioning)."""

from .eta_cache import ETACache
from .hpa_star import HPAStarRouter
from .dispatchers import (
    M_FORBIDDEN,
    U_DEFER_BASE_S,
    DeliveryStop,
    GeneticVRPTW,
    GreedyDispatcher,
    HungarianDispatcher,
    VRPTWResult,
    build_batch_cost_matrices,
    evaluate_batch_cost,
    hungarian_solve,
)
from .repositioning import (
    ACTIONS,
    DoubleQLearningPolicy,
    MEXCLPPolicy,
    NumpyDoubleDQNPolicy,
    SectorMap,
    StaticPostingPolicy,
    compute_role_coverage_potential,
)

__all__ = [
    "ACTIONS",
    "DeliveryStop",
    "DoubleQLearningPolicy",
    "ETACache",
    "GeneticVRPTW",
    "GreedyDispatcher",
    "HPAStarRouter",
    "HungarianDispatcher",
    "MEXCLPPolicy",
    "M_FORBIDDEN",
    "NumpyDoubleDQNPolicy",
    "SectorMap",
    "StaticPostingPolicy",
    "U_DEFER_BASE_S",
    "VRPTWResult",
    "build_batch_cost_matrices",
    "compute_role_coverage_potential",
    "evaluate_batch_cost",
    "hungarian_solve",
]
