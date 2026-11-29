"""Exact Pure-Python / NumPy Statistical Inference & Multiple-Testing Suite (Phase D)."""
from collections import Counter
import math
from typing import Any, Dict, List, Sequence, Tuple
import numpy as np


def wilson_interval(successes: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    """Wilson score confidence interval for binomial proportion; returns (0.0, 0.0) when n == 0."""
    if n <= 0:
        return (0.0, 0.0)
    p = float(successes) / float(n)
    denom = 1.0 + (z * z) / float(n)
    center = (p + (z * z) / (2.0 * float(n))) / denom
    margin = (z * math.sqrt((p * (1.0 - p)) / float(n) + (z * z) / (4.0 * float(n) * float(n)))) / denom
    return (max(0.0, center - margin), min(1.0, center + margin))


def _betacf(a: float, b: float, x: float) -> float:
    """Modified Lentz's continued fraction for regularized incomplete beta (Numerical Recipes)."""
    MAXIT = 200
    EPS = 3e-12
    FPMIN = 1e-300

    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < FPMIN:
        d = FPMIN
    d = 1.0 / d
    h = d

    for m in range(1, MAXIT + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        h *= d * c

        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < EPS:
            break

    return h


def betainc_reg(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    if x > (a + 1.0) / (a + b + 2.0):
        return 1.0 - betainc_reg(b, a, 1.0 - x)
    bt = math.exp(
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log(1.0 - x)
    )
    return bt * _betacf(a, b, x) / a


def student_t_two_sided_p(t_stat: float, df: int) -> float:
    """Exact two-sided p-value for Student's t distribution with df degrees of freedom."""
    if df <= 0:
        return 1.0
    if math.isinf(t_stat):
        return 0.0
    if t_stat == 0.0:
        return 1.0
    x = float(df) / (float(df) + float(t_stat) * float(t_stat))
    return max(0.0, min(1.0, betainc_reg(0.5 * float(df), 0.5, x)))


def student_t_one_sided_less_p(t_stat: float, df: int) -> float:
    """Exact one-sided p-value for H_a: mean(d) < 0."""
    p_two = student_t_two_sided_p(t_stat, df)
    return 0.5 * p_two if t_stat < 0.0 else 1.0 - 0.5 * p_two


def student_t_crit_two_sided(df: int, alpha: float = 0.05) -> float:
    """Critical value t* solving P(|T_df| >= t*) = alpha via 80-step bisection."""
    if df <= 0:
        return float("inf")
    lo, hi = 0.0, 100.0
    while student_t_two_sided_p(hi, df) > alpha and hi < 1e8:
        hi *= 2.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if student_t_two_sided_p(mid, df) > alpha:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _wilcoxon_ranks(diffs: Sequence[float]) -> Tuple[int, float, float, bool, List[int]]:
    nonzero = [float(d) for d in diffs if abs(float(d)) > 1e-12]
    n = len(nonzero)
    if n == 0:
        return 0, 0.0, 0.0, False, []

    indexed = sorted(((abs(d), d) for d in nonzero), key=lambda x: x[0])
    ranks = [0.0] * n
    tie_counts: List[int] = []
    has_ties = False

    i = 0
    while i < n:
        j = i
        while j + 1 < n and abs(indexed[j + 1][0] - indexed[i][0]) <= 1e-12:
            j += 1
        cnt = j - i + 1
        if cnt > 1:
            has_ties = True
            tie_counts.append(cnt)
        avg_rank = 0.5 * ((i + 1) + (j + 1))
        for k in range(i, j + 1):
            ranks[k] = avg_rank
        i = j + 1

    w_plus = sum(ranks[k] for k in range(n) if indexed[k][1] > 0.0)
    w_minus = sum(ranks[k] for k in range(n) if indexed[k][1] < 0.0)
    return n, w_plus, w_minus, has_ties, tie_counts


def _wilcoxon_exact_cdf(n: int, k_max: int) -> float:
    if k_max < 0:
        return 0.0
    max_sum = n * (n + 1) // 2
    if k_max >= max_sum:
        return 1.0
    dp = [0] * (max_sum + 1)
    dp[0] = 1
    for r in range(1, n + 1):
        for s in range(max_sum, r - 1, -1):
            dp[s] += dp[s - r]
    return float(sum(dp[: k_max + 1])) / float(1 << n)


def wilcoxon_signed_rank_two_sided(diffs: Sequence[float]) -> Tuple[float, float]:
    """
    Wilcoxon signed-rank test (two-sided).
    Uses exact DP distribution for n <= 25 without ties; tie-adjusted normal approximation otherwise.
    Returns (W_stat, p_two_sided).
    """
    n, w_plus, w_minus, has_ties, tie_counts = _wilcoxon_ranks(diffs)
    if n == 0:
        return (0.0, 1.0)
    w_stat = min(w_plus, w_minus)

    if not has_ties and n <= 25:
        p = min(1.0, 2.0 * _wilcoxon_exact_cdf(n, int(round(w_stat))))
        return (float(w_stat), float(p))

    mean_w = n * (n + 1) / 4.0
    tie_corr = sum(t_k * (t_k * t_k - 1) for t_k in tie_counts)
    var_w = (n * (n + 1) * (2 * n + 1) - 0.5 * tie_corr) / 24.0
    if var_w <= 0.0:
        return (float(w_stat), 1.0)
    sd_w = math.sqrt(var_w)
    z = (w_stat + 0.5 - mean_w) / sd_w
    p = min(1.0, math.erfc(-z / math.sqrt(2.0)))
    return (float(w_stat), float(max(0.0, p)))


def wilcoxon_signed_rank_one_sided_less(diffs: Sequence[float]) -> Tuple[float, float]:
    """
    Directional Wilcoxon signed-rank test for H_a: median(d) < 0 (small W+).
    Returns (W_plus, p_one_sided_less).
    """
    n, w_plus, _, has_ties, tie_counts = _wilcoxon_ranks(diffs)
    if n == 0:
        return (0.0, 1.0)

    if not has_ties and n <= 25:
        p = min(1.0, _wilcoxon_exact_cdf(n, int(math.floor(w_plus + 1e-9))))
        return (float(w_plus), float(p))

    mean_w = n * (n + 1) / 4.0
    tie_corr = sum(t_k * (t_k * t_k - 1) for t_k in tie_counts)
    var_w = (n * (n + 1) * (2 * n + 1) - 0.5 * tie_corr) / 24.0
    if var_w <= 0.0:
        return (float(w_plus), 1.0)
    sd_w = math.sqrt(var_w)
    z = (w_plus + 0.5 - mean_w) / sd_w
    p = min(1.0, max(0.0, 0.5 * math.erfc(-z / math.sqrt(2.0))))
    return (float(w_plus), float(p))


def paired_bootstrap_ci(
    diffs: Sequence[float],
    n_boot: int = 10_000,
    alpha: float = 0.05,
    seed: int = 0,
) -> Tuple[float, float]:
    """Deterministic paired bootstrap percentile confidence interval."""
    arr = np.asarray(diffs, dtype=np.float64)
    k = len(arr)
    if k == 0:
        return (0.0, 0.0)
    if k == 1:
        val = float(arr[0])
        return (val, val)
    rng = np.random.default_rng(int(seed))
    idx = rng.integers(0, k, size=(int(n_boot), k))
    boot_means = np.mean(arr[idx], axis=1)
    lo = float(np.percentile(boot_means, 100.0 * (alpha / 2.0)))
    hi = float(np.percentile(boot_means, 100.0 * (1.0 - alpha / 2.0)))
    return (lo, hi)


def paired_contrast(
    arm_a: Sequence[float],
    arm_b: Sequence[float],
    contrast_name: str,
    metric: str,
    seed: int = 0,
) -> Dict[str, Any]:
    """Computes full parametric & non-parametric paired contrast (d = arm_a - arm_b)."""
    a = np.asarray(arm_a, dtype=np.float64)
    b = np.asarray(arm_b, dtype=np.float64)
    if len(a) != len(b):
        raise ValueError(f"Paired arms must have identical length: {len(a)} vs {len(b)}")
    k = len(a)
    d = a - b
    df = max(0, k - 1)
    mean_a = float(np.mean(a)) if k > 0 else 0.0
    mean_b = float(np.mean(b)) if k > 0 else 0.0
    d_bar = float(np.mean(d)) if k > 0 else 0.0
    s_d = float(np.std(d, ddof=1)) if k > 1 else 0.0

    if k <= 1:
        t_stat = 0.0
        p_two = 1.0
        p_one = 1.0
        d_z = 0.0
        ci_t = [d_bar, d_bar]
    elif s_d == 0.0:
        if d_bar == 0.0:
            t_stat, p_two, p_one, d_z = 0.0, 1.0, 1.0, 0.0
        else:
            sign = 1.0 if d_bar > 0.0 else -1.0
            t_stat = sign * float("inf")
            p_two = 0.0
            p_one = 0.0 if d_bar < 0.0 else 1.0
            d_z = sign * float("inf")
        ci_t = [d_bar, d_bar]
    else:
        se = s_d / math.sqrt(float(k))
        t_stat = d_bar / se
        p_two = student_t_two_sided_p(t_stat, df)
        p_one = student_t_one_sided_less_p(t_stat, df)
        d_z = d_bar / s_d
        t_crit = student_t_crit_two_sided(df, alpha=0.05)
        ci_t = [d_bar - t_crit * se, d_bar + t_crit * se]

    blo, bhi = paired_bootstrap_ci(d, n_boot=10_000, alpha=0.05, seed=seed)
    w_stat, w_p_two = wilcoxon_signed_rank_two_sided(d)
    _, w_p_one = wilcoxon_signed_rank_one_sided_less(d)

    return {
        "contrast": contrast_name,
        "metric": metric,
        "k": k,
        "df": df,
        "mean_a": mean_a,
        "mean_b": mean_b,
        "d_bar": d_bar,
        "s_d": s_d,
        "t": t_stat,
        "t_p_two_sided": p_two,
        "t_p_one_sided_less": p_one,
        "ci95_t": ci_t,
        "ci95_bootstrap": [blo, bhi],
        "d_z": d_z,
        "wilcoxon_stat": w_stat,
        "wilcoxon_p_two_sided": w_p_two,
        "wilcoxon_p_one_sided_less": w_p_one,
    }


def holm_bonferroni(p_values: Dict[str, float], alpha: float = 0.05) -> Dict[str, Dict[str, Any]]:
    """
    Step-down Holm-Bonferroni multiple-testing correction.
    Returns {hyp_id: {'raw_p', 'threshold', 'adjusted_p', 'rejected'}}.
    """
    m = len(p_values)
    if m == 0:
        return {}
    ordered = sorted(p_values.items(), key=lambda kv: (float(kv[1]), kv[0]))
    results: Dict[str, Dict[str, Any]] = {}
    still_rejecting = True
    prev_adj = 0.0

    for rank_idx, (hyp_id, raw_p) in enumerate(ordered, start=1):
        raw_p = float(raw_p)
        thresh = alpha / float(m - rank_idx + 1)
        adj_p = min(1.0, max(prev_adj, raw_p * float(m - rank_idx + 1)))
        prev_adj = adj_p
        if still_rejecting and raw_p <= thresh:
            rejected = True
        else:
            still_rejecting = False
            rejected = False
        results[hyp_id] = {
            "raw_p": raw_p,
            "threshold": thresh,
            "adjusted_p": adj_p,
            "rejected": rejected,
        }

    return results


def regression_gate(
    diffs: Sequence[float],
    baseline_mean: float,
    tolerance: float = 0.05,
    higher_is_worse: bool = True,
    alpha: float = 0.05,
) -> Dict[str, Any]:
    """
    CI-based regression gate normalizing sign so positive eff_d means degradation.
    Flags point degradation > tolerance and CI lower bound > tolerance * |baseline_mean|.
    """
    arr = np.asarray(diffs, dtype=np.float64)
    k = len(arr)
    eff_d = arr if higher_is_worse else -arr
    denom = max(1e-9, abs(float(baseline_mean)))

    if k == 0:
        return {
            "k": 0,
            "point_degradation_pct": 0.0,
            "ci95_lower_pct": 0.0,
            "ci95_upper_pct": 0.0,
            "flagged_point": False,
            "flagged_ci": False,
            "underpowered_warning": True,
        }

    mean_eff = float(np.mean(eff_d))
    if k > 1:
        se = float(np.std(eff_d, ddof=1)) / math.sqrt(float(k))
        t_crit = student_t_crit_two_sided(k - 1, alpha=alpha)
        ci_lo = mean_eff - t_crit * se
        ci_hi = mean_eff + t_crit * se
    else:
        ci_lo, ci_hi = mean_eff, mean_eff

    return {
        "k": k,
        "point_degradation_pct": 100.0 * mean_eff / denom,
        "ci95_lower_pct": 100.0 * ci_lo / denom,
        "ci95_upper_pct": 100.0 * ci_hi / denom,
        "flagged_point": bool(mean_eff > tolerance * denom),
        "flagged_ci": bool(ci_lo > tolerance * denom),
        "underpowered_warning": bool(k < 10),
    }
