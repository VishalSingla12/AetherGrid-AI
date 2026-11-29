"""
Aether Core Simulation Package
"""

from .graph import DirectedGraph, NodeData, EdgeData, TerrainType
from .pricing import (
    CostModelParameters,
    calculate_edge_cost,
    compute_admissible_heuristic,
    calculate_effective_speed_mps,
)
from .weather import WeatherType, WeatherManager
from .congestion import CongestionManager
from .hazards import HazardManager, HazardRecord
from .traversal import find_shortest_path, RouteResult
from .rng import DeterministicRNG, canonical_json, canonical_sha256
from .incidents import (
    IncidentCategory,
    IncidentStatus,
    Incident,
    NHPPIncidentGenerator,
    DIURNAL_SCHEDULE,
    CATEGORY_SPEC,
)
from .agents import (
    AgentRole,
    AgentStatus,
    EnergyProfile,
    Agent,
    advance_agent_kinematics,
    EMERGENCY_ROLES,
    ELIGIBLE_ROLES,
)
from .engine import (
    SimulationConfig,
    SimulationEngine,
    SimulationReport,
    nearest_idle_dispatcher,
    wilson_interval,
)

__all__ = [
    "DirectedGraph",
    "NodeData",
    "EdgeData",
    "TerrainType",
    "CostModelParameters",
    "calculate_edge_cost",
    "compute_admissible_heuristic",
    "calculate_effective_speed_mps",
    "WeatherType",
    "WeatherManager",
    "CongestionManager",
    "HazardManager",
    "HazardRecord",
    "find_shortest_path",
    "RouteResult",
    "DeterministicRNG",
    "canonical_json",
    "canonical_sha256",
    "IncidentCategory",
    "IncidentStatus",
    "Incident",
    "NHPPIncidentGenerator",
    "DIURNAL_SCHEDULE",
    "CATEGORY_SPEC",
    "AgentRole",
    "AgentStatus",
    "EnergyProfile",
    "Agent",
    "advance_agent_kinematics",
    "EMERGENCY_ROLES",
    "ELIGIBLE_ROLES",
    "SimulationConfig",
    "SimulationEngine",
    "SimulationReport",
    "nearest_idle_dispatcher",
    "wilson_interval",
]
