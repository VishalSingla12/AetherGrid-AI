"""
Aether Phase A Simulation Engine & Formal Invariant Verification Test Suite
Verifies:
1. Determinism and cryptographic SHA-256 reproducibility (Invariant I4).
2. NHPP demand generator time-rescaling theorem and Exp(1) KS test.
3. Lognormal service duration distribution moments.
4. CC-CV battery charging monotonicity and zero-recovery (Invariant I2).
5. Tare vehicle propulsion energy consumption physics.
6. Siren mode physical travel velocity superiority.
7. FSM guard precedence and low-battery preemption lifecycle.
8. Grace exit and 1-tick topological replan upon corridor closure (Invariants I1 + H3).
9. Fleet conservation and post-horizon drain-out (Invariants I6 + I3).
"""

import math
import unittest
import numpy as np

from Aether.core.agents import (
    Agent,
    AgentRole,
    AgentStatus,
    advance_agent_kinematics,
)
from Aether.core.engine import (
    SimulationConfig,
    SimulationEngine,
    SimulationReport,
    wilson_interval,
)
from Aether.core.graph import DirectedGraph, TerrainType
from Aether.core.hazards import HazardManager
from Aether.core.incidents import (
    CATEGORY_SPEC,
    Incident,
    IncidentCategory,
    IncidentStatus,
    NHPPIncidentGenerator,
)
from Aether.core.pricing import CostModelParameters, calculate_effective_speed_mps
from Aether.core.rng import DeterministicRNG


class TestPhaseASimulationEngine(unittest.TestCase):
    """Rigorous verification suite for Phase A simulation invariants and dynamics."""

    def setUp(self):
        # 8x8 urban grid with designated depot and charging station
        self.grid = DirectedGraph.generate_grid_network(
            rows=8, cols=8, spacing_meters=200.0, highway_rows=[2, 5], highway_cols=[2, 5]
        )
        self.grid.nodes[0].is_depot = True
        self.grid.nodes[0].is_charging_station = True
        self.grid.nodes[28].is_charging_station = True
        self.grid.nodes[63].is_hospital = True

    def test_determinism_sha256_identical(self):
        """Invariant I4: Two independent runs with identical seed produce identical hashes."""
        cfg_a = SimulationConfig(seed=123, horizon_s=600.0, drain_after_horizon=False)
        cfg_b = SimulationConfig(seed=123, horizon_s=600.0, drain_after_horizon=False)
        cfg_c = SimulationConfig(seed=999, horizon_s=600.0, drain_after_horizon=False)

        grid_a = DirectedGraph.generate_grid_network(rows=8, cols=8, spacing_meters=200.0)
        grid_b = DirectedGraph.generate_grid_network(rows=8, cols=8, spacing_meters=200.0)
        grid_c = DirectedGraph.generate_grid_network(rows=8, cols=8, spacing_meters=200.0)

        eng_a = SimulationEngine(grid_a, config=cfg_a)
        rep_a = eng_a.run()

        eng_b = SimulationEngine(grid_b, config=cfg_b)
        rep_b = eng_b.run()

        eng_c = SimulationEngine(grid_c, config=cfg_c)
        rep_c = eng_c.run()

        self.assertEqual(rep_a.log_sha256, rep_b.log_sha256)
        self.assertEqual(rep_a.total_ticks, rep_b.total_ticks)
        self.assertEqual(rep_a.incidents_completed, rep_b.incidents_completed)
        self.assertAlmostEqual(rep_a.mean_response_s, rep_b.mean_response_s, places=5)
        self.assertNotEqual(rep_a.log_sha256, rep_c.log_sha256)

    def test_nhpp_time_rescaling_exponential(self):
        """NHPP verification: time-rescaled arrival intervals Delta Lambda ~ Exp(1)."""
        rng = DeterministicRNG.from_seed(42)
        gen = NHPPIncidentGenerator(
            self.grid, rng, lambda_0_per_hour=60.0, start_hour_of_day=7.0
        )
        horizon = 86400.0  # 24 hours
        incidents = gen.generate_all(horizon)
        self.assertGreater(len(incidents), 500)

        # Compute rescaled intervals Delta Lambda_i = Lambda(T_i) - Lambda(T_{i-1})
        rescaled_gaps = []
        for i in range(1, len(incidents)):
            t_prev = incidents[i - 1].arrival_time_s
            t_curr = incidents[i].arrival_time_s
            d_lambda = gen.cumulative_intensity(t_curr) - gen.cumulative_intensity(t_prev)
            rescaled_gaps.append(d_lambda)

        mean_gap = float(np.mean(rescaled_gaps))
        self.assertGreaterEqual(mean_gap, 0.90)
        self.assertLessEqual(mean_gap, 1.10)

        # One-sample Kolmogorov-Smirnov test against standard Exp(1) CDF: F(x) = 1 - exp(-x)
        sorted_gaps = np.sort(rescaled_gaps)
        n = len(sorted_gaps)
        exp_cdf = 1.0 - np.exp(-sorted_gaps)
        d_plus = np.max((np.arange(1, n + 1) / n) - exp_cdf)
        d_minus = np.max(exp_cdf - (np.arange(0, n) / n))
        d_ks = max(d_plus, d_minus)

        # Critical value at alpha = 0.01 is 1.63 / sqrt(N)
        crit_val = 1.63 / math.sqrt(n)
        self.assertLess(d_ks, crit_val, f"KS test rejected Exp(1): D={d_ks:.4f} >= crit={crit_val:.4f}")

    def test_lognormal_service_moments(self):
        """Verify lognormal service parameterization reproduces theoretical mean and std."""
        rng = DeterministicRNG.from_seed(42)
        spec = CATEGORY_SPEC[IncidentCategory.EMERGENCY_MEDICAL]
        m = spec.service_mean_s
        s = spec.service_std_s
        sigma_sq = math.log(1.0 + (s * s) / (m * m))
        mu = math.log(m) - sigma_sq / 2.0

        n_samples = 3000
        samples = [float(rng.service.lognormal(mean=mu, sigma=math.sqrt(sigma_sq))) for _ in range(n_samples)]

        sample_mean = float(np.mean(samples))
        sample_std = float(np.std(samples))

        self.assertAlmostEqual(sample_mean, m, delta=m * 0.05)
        self.assertAlmostEqual(sample_std, s, delta=s * 0.10)

    def test_cc_cv_charging_monotonic_and_zero_recovery(self):
        """Invariant I2: CC-CV charging is strictly non-decreasing and recovers from 0.0 SoC."""
        agent = Agent(id=0, role=AgentRole.AMBULANCE, current_node=0, battery=0.0, status=AgentStatus.RECHARGING)
        grid = DirectedGraph("ChargeGrid")
        grid.add_node(0, x=0.0, y=0.0, is_charging_station=True)

        dt = 1.0
        ticks = 0
        prev_b = agent.battery
        while agent.battery < agent.energy.ready_soc and ticks < 10000:
            advance_agent_kinematics(agent, grid, dt=dt)
            self.assertGreater(agent.battery, prev_b, f"Battery stalled at tick {ticks}: {agent.battery}")
            self.assertLessEqual(agent.battery, 1.0)
            prev_b = agent.battery
            ticks += 1

        self.assertGreaterEqual(agent.battery, agent.energy.ready_soc)

    def test_empty_vehicle_propulsion_energy(self):
        """Verify tare empty-vehicle propulsion consumes strictly more power than idle."""
        agent_idle = Agent(id=1, role=AgentRole.AMBULANCE, current_node=0, battery=1.0, status=AgentStatus.IDLE, cargo_kg=0.0)
        agent_move = Agent(
            id=2, role=AgentRole.AMBULANCE, current_node=0, battery=1.0, status=AgentStatus.ENROUTE,
            cargo_kg=0.0, route=[0, 1], route_index=0
        )

        grid = DirectedGraph("PwrGrid")
        grid.add_node(0, x=0.0, y=0.0)
        grid.add_node(1, x=500.0, y=0.0)
        grid.add_edge(0, 1, length_meters=500.0, free_flow_speed_mps=15.0)

        dt = 10.0
        advance_agent_kinematics(agent_idle, grid, dt=dt)
        advance_agent_kinematics(agent_move, grid, dt=dt)

        self.assertGreater(agent_move.total_energy_consumed_j, agent_idle.total_energy_consumed_j)

    def test_siren_physical_speed_exceeds_civilian(self):
        """Verify siren mode achieves higher physical speed on congested corridor."""
        grid = DirectedGraph("CongGrid")
        grid.add_node(0, x=0.0, y=0.0)
        grid.add_node(1, x=200.0, y=0.0)
        edge = grid.add_edge(0, 1, length_meters=200.0, free_flow_speed_mps=20.0)
        edge.congestion = 0.90

        v_civilian = calculate_effective_speed_mps(edge, weather_multiplier=1.0, is_siren=False)
        v_siren = calculate_effective_speed_mps(edge, weather_multiplier=1.0, is_siren=True)

        self.assertGreater(v_siren, v_civilian)

    def test_fsm_guard_precedence_and_preemption(self):
        """Verify FSM preemption releases call back to BUFFERED and routes to charger."""
        cfg = SimulationConfig(seed=42, dt_s=1.0, horizon_s=100.0, drain_after_horizon=False)
        agent = Agent(
            id=0, role=AgentRole.AMBULANCE, current_node=1, battery=0.11, status=AgentStatus.ENROUTE,
            assigned_incident_id=999, target_node=50, route=[1, 2, 50], route_index=0
        )
        engine = SimulationEngine(self.grid, config=cfg, agents=[agent])

        inc = Incident(
            id=999,
            category=IncidentCategory.EMERGENCY_MEDICAL,
            node_id=50,
            arrival_time_s=10.0,
            deadline_s=490.0,
            earliest_time_s=10.0,
            base_weight=1.0,
            current_weight=1.0,
            service_duration_s=100.0,
            status=IncidentStatus.ASSIGNED,
            assigned_agent_id=agent.id,
        )
        engine.incidents[999] = inc

        # Execute one step to trigger FSM pre-dispatch guard
        engine.step()

        # Agent should have released incident and transitioned to SEEKING_CHARGER
        self.assertEqual(agent.status, AgentStatus.SEEKING_CHARGER)
        self.assertIsNone(agent.assigned_incident_id)
        self.assertIn(999, engine.buffered_ids)
        self.assertEqual(inc.status, IncidentStatus.BUFFERED)
        self.assertEqual(inc.arrival_time_s, 10.0)

        # Step until docking, recharging with monotonic SoC, and returning to IDLE
        saw_recharging = False
        prev_b = 0.0
        for _ in range(5000):
            engine.step()
            if agent.status == AgentStatus.RECHARGING:
                if not saw_recharging:
                    saw_recharging = True
                    prev_b = agent.battery
                else:
                    self.assertGreaterEqual(agent.battery, prev_b - 1e-12)
                    prev_b = agent.battery
            if agent.status == AgentStatus.IDLE and saw_recharging:
                break

        self.assertTrue(saw_recharging)
        self.assertEqual(agent.status, AgentStatus.IDLE)
        self.assertGreaterEqual(agent.battery, agent.energy.ready_soc)

    def test_grace_exit_and_one_tick_reroute_on_closure(self):
        """Invariants I1 + H3: Grace exit allows agent to clear mid-edge, replanning avoids next closed edge."""
        grid = DirectedGraph("LinearGrid")
        for i in range(4):
            grid.add_node(i, x=float(i * 100), y=0.0)
        # 0 -> 1 -> 2 -> 3
        grid.add_edge(0, 1, length_meters=100.0, free_flow_speed_mps=10.0, bidirectional=True)
        grid.add_edge(1, 2, length_meters=100.0, free_flow_speed_mps=10.0, bidirectional=True)
        grid.add_edge(2, 3, length_meters=100.0, free_flow_speed_mps=10.0, bidirectional=True)
        # Detour route: 1 -> 4 -> 3
        grid.add_node(4, x=100.0, y=100.0)
        grid.add_edge(1, 4, length_meters=100.0, free_flow_speed_mps=10.0, bidirectional=True)
        grid.add_edge(4, 3, length_meters=150.0, free_flow_speed_mps=10.0, bidirectional=True)

        cfg = SimulationConfig(seed=42, dt_s=1.0, horizon_s=50.0, drain_after_horizon=False)
        engine = SimulationEngine(grid, config=cfg)

        agent = engine.agents[0]
        agent.status = AgentStatus.ENROUTE
        agent.target_node = 3
        agent.route = [0, 1, 2, 3]
        agent.route_index = 0
        agent.active_edge = (0, 1)
        agent.edge_progress = 0.5  # Mid-edge on (0, 1)

        # Sever both (0, 1) and (1, 2)
        grid.close_edge(0, 1, reason="Flash Collapse")
        grid.close_edge(1, 2, reason="Secondary Collapse")

        # Step engine
        engine.step()

        # Agent must not crash, must not enter (1, 2), and must have zero invariant violations
        self.assertEqual(engine.invariant_violations, 0)
        # Run until destination or stable
        for _ in range(30):
            engine.step()

        self.assertNotIn((1, 2), [(agent.route[k], agent.route[k+1]) for k in range(len(agent.route)-1)])
        self.assertEqual(engine.invariant_violations, 0)

    def test_fleet_conservation_and_drain_out(self):
        """Invariants I6 + I3: 1200s simulation finishes all calls with zero unserved calls and verified SLA logging."""
        cfg = SimulationConfig(
            seed=42,
            dt_s=1.0,
            horizon_s=600.0,
            drain_after_horizon=True,
            max_drain_s=3600.0,
            lambda_0_per_hour=20.0,
        )
        engine = SimulationEngine(self.grid, config=cfg)
        report = engine.run()

        self.assertEqual(report.incidents_unserved, 0)
        self.assertEqual(report.invariant_violations, 0)
        self.assertGreater(report.incidents_completed, 0)

        # Invariant I3 verification: every completed incident has non-empty path trace
        for inc in engine.incidents.values():
            if inc.status == IncidentStatus.COMPLETED:
                self.assertGreaterEqual(len(inc.path_trace), 1)
                self.assertIsNotNone(inc.sla_met)

        self.assertEqual(report.breaches, sum(1 for inc in engine.incidents.values() if inc.status == IncidentStatus.COMPLETED and not inc.sla_met))


if __name__ == "__main__":
    unittest.main()
