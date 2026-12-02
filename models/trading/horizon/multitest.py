"""
Multiple-comparison tools (2026-12-02, Kimi review). Research only.

When one picks the best of several rules, the best looks good by luck. Two standard answers:
- White's Reality Check (bootstrap): is the BEST rule's average better than zero once we admit we looked at all of them?
- Deflated Sharpe ratio (Bailey and Lopez de Prado): is the best rule's Sharpe still above what pure luck would give
  as the best of N tries, allowing for skew and fat tails?
Sidak in research_registry still controls each separate test claim; these two cover 'we tried many variants'.
"""
from __future__ import annotations
import numpy as np
from scipy.stats import norm

EULER = 0.5772156649


def reality_check(X: np.ndarray, n_boot: int = 4000, block: int = 2, seed: int = 11) -> dict:
    """X: periods x rules matrix of returns (benchmark = 0). H0: no rule has mean > 0. Circular block bootstrap."""
    X = np.asarray(X, dtype=float)
    n, k = X.shape
    if n < 8 or k < 1:
        return {"status": "too few periods"}
    mean = X.mean(axis=0)
    v = np.sqrt(n) * mean.max()
    rng = np.random.default_rng(seed)
    n_blocks = int(np.ceil(n / block))
    count = 0
    for _ in range(n_boot):
        starts = rng.integers(0, n, n_blocks)
        idx = ((starts[:, None] + np.arange(block)[None, :]) % n).ravel()[:n]
        vb = np.sqrt(n) * (X[idx].mean(axis=0) - mean).max()
        count += vb >= v
    return {"status": "ok", "p_value": round((count + 1) / (n_boot + 1), 4), "best_rule_index": int(mean.argmax()),
            "periods": n, "rules": k}


def deflated_sharpe(returns: np.ndarray, n_trials: int, trial_sharpes: np.ndarray | None = None) -> dict:
    """Probability that the true Sharpe of the chosen series is above zero after correcting for having picked it
    as the best of n_trials. `returns` per-period; Sharpe is per period (not annualised)."""
    r = np.asarray(returns, dtype=float)
    n = len(r)
    if n < 8 or r.std(ddof=1) == 0:
        return {"status": "too few periods"}
    sr = r.mean() / r.std(ddof=1)
    z = (r - r.mean()) / r.std(ddof=1)
    skew, kurt = float((z ** 3).mean()), float((z ** 4).mean())
    var_sr = float(np.var(trial_sharpes, ddof=1)) if trial_sharpes is not None and len(trial_sharpes) > 1 else 1.0 / n
    n_trials = max(1, int(n_trials))
    sr0 = np.sqrt(var_sr) * ((1 - EULER) * norm.ppf(1 - 1.0 / n_trials) + EULER * norm.ppf(1 - 1.0 / (n_trials * np.e))) if n_trials > 1 else 0.0
    denom = np.sqrt(max(1e-12, 1 - skew * sr + (kurt - 1) / 4.0 * sr ** 2))
    dsr = float(norm.cdf((sr - sr0) * np.sqrt(n - 1) / denom))
    return {"status": "ok", "sharpe_per_period": round(float(sr), 4), "luck_benchmark": round(float(sr0), 4),
            "deflated_sharpe_prob": round(dsr, 4), "trials": n_trials, "skew": round(skew, 2), "kurtosis": round(kurt, 2)}
