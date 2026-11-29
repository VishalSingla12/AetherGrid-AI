"""AetherGrid-AI Phase D Statistical Verification, Training Calibration & Empirical Benchmark Suite."""

from .stats import (
    betainc_reg,
    holm_bonferroni,
    paired_bootstrap_ci,
    paired_contrast,
    regression_gate,
    student_t_crit_two_sided,
    student_t_one_sided_less_p,
    student_t_two_sided_p,
    wilcoxon_signed_rank_one_sided_less,
    wilcoxon_signed_rank_two_sided,
    wilson_interval,
)
from .training import (
    estimate_sector_demand_weights,
    train_double_dqn_policy,
    train_double_q_policy,
)
from .benchmark_runner import (
    SCENARIOS,
    VerificationRunner,
    run_determinism_audit,
    run_h3_disruption_suite,
    run_parameter_sweep,
)

__all__ = [
    "SCENARIOS",
    "VerificationRunner",
    "betainc_reg",
    "estimate_sector_demand_weights",
    "holm_bonferroni",
    "paired_bootstrap_ci",
    "paired_contrast",
    "regression_gate",
    "run_determinism_audit",
    "run_h3_disruption_suite",
    "run_parameter_sweep",
    "student_t_crit_two_sided",
    "student_t_one_sided_less_p",
    "student_t_two_sided_p",
    "train_double_dqn_policy",
    "train_double_q_policy",
    "wilcoxon_signed_rank_one_sided_less",
    "wilcoxon_signed_rank_two_sided",
    "wilson_interval",
]
