"""Automated Verification Suite for Phase D Statistical & Verification Harness."""
import os
import tempfile
import unittest
import numpy as np

from Aether.ai import HungarianDispatcher
from Aether.core import DirectedGraph, SimulationConfig, SimulationEngine
from Aether.verification import (
    VerificationRunner,
    holm_bonferroni,
    paired_bootstrap_ci,
    regression_gate,
    run_determinism_audit,
    run_h3_disruption_suite,
    student_t_crit_two_sided,
    train_double_q_policy,
    wilcoxon_signed_rank_two_sided,
)
from Aether.web.live_sim import LiveSimulationController, _build_default_fleet


class TestPhaseDVerificationSuite(unittest.TestCase):
    def test_pure_python_student_t_and_wilcoxon_exact_values(self):
        """Verifies exact Student-t critical values and exact DP Wilcoxon p-values."""
        self.assertAlmostEqual(student_t_crit_two_sided(4, alpha=0.05), 2.776445, places=5)
        self.assertAlmostEqual(student_t_crit_two_sided(19, alpha=0.05), 2.093024, places=5)

        _, p5 = wilcoxon_signed_rank_two_sided([1.0, 2.0, 3.0, 4.0, 5.0])
        self.assertAlmostEqual(p5, 0.0625, places=10)

        _, p6 = wilcoxon_signed_rank_two_sided([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
        self.assertAlmostEqual(p6, 0.03125, places=10)

    def test_holm_bonferroni_stepdown_and_m2_family(self):
        """Verifies exact step-down rejection and monotone adjusted p-values for m=2 family."""
        hb1 = holm_bonferroni({"H1": 0.012, "H2": 0.041}, alpha=0.05)
        self.assertEqual(set(hb1.keys()), {"H1", "H2"})
        self.assertNotIn("H3", hb1)
        self.assertAlmostEqual(hb1["H1"]["threshold"], 0.025, places=8)
        self.assertAlmostEqual(hb1["H1"]["adjusted_p"], 0.024, places=8)
        self.assertTrue(hb1["H1"]["rejected"])
        self.assertAlmostEqual(hb1["H2"]["threshold"], 0.05, places=8)
        self.assertAlmostEqual(hb1["H2"]["adjusted_p"], 0.041, places=8)
        self.assertTrue(hb1["H2"]["rejected"])

        # First rank fails -> second must also fail
        hb2 = holm_bonferroni({"H1": 0.030, "H2": 0.040}, alpha=0.05)
        self.assertFalse(hb2["H1"]["rejected"])
        self.assertFalse(hb2["H2"]["rejected"])
        self.assertAlmostEqual(hb2["H2"]["adjusted_p"], 0.060, places=8)

    def test_bootstrap_ci_and_regression_gate(self):
        """Verifies seeded bootstrap CI determinism and CI-based regression gates."""
        diffs = [-5.0, -3.0, -4.0, -2.5, -6.0, -3.5]
        ci1 = paired_bootstrap_ci(diffs, n_boot=2000, seed=123)
        ci2 = paired_bootstrap_ci(diffs, n_boot=2000, seed=123)
        self.assertEqual(ci1, ci2)
        self.assertLess(ci1[0], ci1[1])

        # Severe degradation when higher is worse (e.g. +15s on 100s baseline)
        gate_bad = regression_gate([15.0] * 12, baseline_mean=100.0, tolerance=0.05, higher_is_worse=True)
        self.assertTrue(gate_bad["flagged_point"])
        self.assertTrue(gate_bad["flagged_ci"])
        self.assertFalse(gate_bad["underpowered_warning"])

        # Severe degradation when higher is better (e.g. -0.15 on 0.90 SLA)
        gate_sla = regression_gate([-0.15] * 6, baseline_mean=0.90, tolerance=0.05, higher_is_worse=False)
        self.assertTrue(gate_sla["flagged_point"])
        self.assertTrue(gate_sla["underpowered_warning"])

    def test_rl_train_freeze_and_episode_reset_isolation(self):
        """Frozen policy does not mutate Q-tables during eval and produces identical SHA-256 on repeat."""
        def g_fac():
            return DirectedGraph.generate_grid_network(10, 10, spacing_meters=200.0)

        def f_fac(g):
            return _build_default_fleet(g, fleet_size=9)

        pol, tel = train_double_q_policy(
            g_fac, f_fac, train_seeds=[100, 101], horizon_s=600.0, lambda_0_per_hour=24.0, start_hour_of_day=7.0
        )
        self.assertFalse(pol.training)
        self.assertEqual(pol.epsilon, 0.0)
        self.assertGreater(tel["states_visited"], 0)

        q_a_snap = {k: v.copy() for k, v in pol.q_a.items()}
        q_b_snap = {k: v.copy() for k, v in pol.q_b.items()}

        def eval_once():
            g = g_fac()
            pol.graph = g
            pol.fallback_policy.graph = g
            pol.reset_episode_state()
            eng = SimulationEngine(
                g,
                config=SimulationConfig(seed=5, horizon_s=600.0, lambda_0_per_hour=24.0),
                agents=f_fac(g),
                dispatcher_cb=HungarianDispatcher(),
                reposition_cb=pol,
            )
            return eng.run().log_sha256

        sha1 = eval_once()
        sha2 = eval_once()
        self.assertEqual(sha1, sha2)
        self.assertEqual(set(pol.q_a.keys()), set(q_a_snap.keys()))
        self.assertEqual(set(pol.q_b.keys()), set(q_b_snap.keys()))
        for k in q_a_snap:
            self.assertTrue(np.allclose(pol.q_a[k], q_a_snap[k], atol=0.0))
        for k in q_b_snap:
            self.assertTrue(np.allclose(pol.q_b[k], q_b_snap[k], atol=0.0))

    def test_h3_disruption_suite_all_scenarios_confirmed(self):
        """All 5 deterministic H3 disruption scenarios must confirm with 0 violations and <=1 tick lag."""
        res = run_h3_disruption_suite()
        self.assertEqual(res["verdict"], "CONFIRMED")
        self.assertEqual(len(res["scenarios"]), 5)
        for sc in res["scenarios"]:
            self.assertEqual(sc["invariant_violations"], 0)
            self.assertLessEqual(sc["reroute_lag_ticks"], 1)
            self.assertEqual(sc["incidents_unserved"], 0)
            self.assertTrue(sc["replay_sha256_match"])

    def test_determinism_audit_headless_and_live_controller(self):
        """Headless repeat + LiveSimulationController produce identical SHA-256 digests."""
        audit = run_determinism_audit(seed=42, ticks=200)
        self.assertTrue(audit["passed"])
        self.assertEqual(audit["headless_sha_1"], audit["headless_sha_2"])
        self.assertEqual(audit["headless_sha_1"], audit["live_controller_sha"])

    def test_verification_runner_smoke_crn_and_schema(self):
        """Runs 'smoke' with k=5, train_episodes=3; asserts aeg-bench-1 schema, verdicts, and 0 violations."""
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "smoke_phase_d.json")
            runner = VerificationRunner(
                scenario_name="smoke",
                test_seeds=[1, 2, 3, 4, 5],
                train_seeds=[1000, 1001, 1002],
            )
            rep = runner.run(output_path=out_path)
            self.assertTrue(os.path.exists(out_path))
            self.assertEqual(rep["schema"], "aeg-bench-1")
            self.assertEqual(rep["k_test_seeds"], 5)
            self.assertIn(rep["verdicts"]["H1"], ("CONFIRMED", "FALSIFIED"))
            self.assertIn(rep["verdicts"]["H2"], ("CONFIRMED", "FALSIFIED"))
            self.assertEqual(rep["verdicts"]["H3"], "CONFIRMED")
            for arm_sum in rep["arm_summaries"].values():
                self.assertEqual(arm_sum["invariant_violations"], 0)

    def test_live_sim_kpis_update_on_arrival_before_completion(self):
        """Regression test: at t=360s with servicing > 0, arrived > 0 and mean_response_s > 0.0."""
        g = DirectedGraph.generate_grid_network(12, 12, spacing_meters=200.0)
        ctl = LiveSimulationController(g, seed=42, strategy="hungarian", fleet_size=9, horizon_s=600.0, lambda_0_per_hour=24.0)
        kf = ctl.step_ticks(360)
        self.assertGreater(kf["kpis"]["status_counts"]["servicing"] + kf["kpis"]["completed"], 0)
        self.assertGreater(kf["kpis"]["arrived"], 0)
        self.assertGreater(kf["kpis"]["mean_response_s"], 0.0)
