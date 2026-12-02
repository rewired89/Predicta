"""
Alpha check for the famous rules (2026-12-02, chunk 4). Research only, changes no engine.

A rule that 'works' may just be riding the market, size, value, profitability, investment or momentum factors.
Regress each rule's long-short return per period on Ken French's factors compounded over the same dates; the
INTERCEPT is what is left after removing those exposures. Standard errors are Newey-West (robust to overlap and
autocorrelation). Also reports the correlation between our 12-1 momentum spread and French's own momentum factor:
if that is not clearly positive, our implementation does not reproduce the published rule and nothing else counts.
Pre-registered in the research registry; the bar is its Sidak level.
"""
from __future__ import annotations
import numpy as np
import pandas as pd
from scipy.stats import t as tdist

TEST_NAME = "Factor alpha: famous rules vs Fama-French 5 + momentum"
HYPOTHESIS = "Each famous rule keeps a positive intercept after removing market, size, value, profitability, investment and momentum exposure"
METRIC = "Newey-West t-statistic of the regression intercept, per period"
PASS_RULE = "intercept t-stat above the one-sided normal cutoff at the registry's Sidak confidence level"
FULL = ["mkt_rf", "smb", "hml", "rmw", "cma", "mom"]
SMALL = ["mkt_rf", "smb", "hml", "mom"]


def ols_nw(y: np.ndarray, X: np.ndarray, lags: int = 2):
    """OLS with Newey-West (Bartlett) standard errors. X must include the constant column."""
    n, k = X.shape
    XtXi = np.linalg.inv(X.T @ X)
    beta = XtXi @ X.T @ y
    e = y - X @ beta
    S = (X * e[:, None]).T @ (X * e[:, None])
    for L in range(1, lags + 1):
        w = 1 - L / (lags + 1)
        G = (X[L:] * e[L:, None]).T @ (X[:-L] * e[:-L, None])
        S += w * (G + G.T)
    V = XtXi @ S @ XtXi * n / max(1, n - k)
    se = np.sqrt(np.diag(V))
    return beta, se, beta / se


def compound_over(ff: pd.DataFrame, cols: list, starts: list, ends: list) -> np.ndarray:
    """Compounded factor return (decimal) over (start, end] for each period; daily values are percent."""
    d = ff.set_index("d")
    out = np.full((len(starts), len(cols)), np.nan)
    for i, (a, b) in enumerate(zip(starts, ends)):
        seg = d.loc[(d.index > str(a)) & (d.index <= str(b)), cols] / 100.0
        if len(seg) >= 3:
            out[i] = (1 + seg).prod(axis=0).values - 1
    return out


def run_alpha_test(bars: pd.DataFrame, ff: pd.DataFrame, horizon: int = 20, register: bool = True) -> dict:
    from models.trading.horizon.factors import factor_period_spreads, FACTORS
    if ff is None or ff.empty:
        return {"status": "no factor data", "hint": "run POST /trade/french/refresh first (downloads Ken French's free data)"}
    sp = factor_period_spreads(bars, horizon)
    if not sp:
        return {"status": "not enough stocks or history"}
    level, reg_id = 0.95, None
    if register:
        try:
            from models.trading.shared import research_registry as rr
            rep = rr.registry_report()
            level = rep["needed_confidence_pct"] / 100.0
            have = [t for t in rep["registered_tests"] if t["name"] == TEST_NAME]
            reg_id = have[0]["id"] if have else rr.register_test(TEST_NAME, HYPOTHESIS, METRIC, PASS_RULE)["id"]
        except Exception:
            pass
    ppy = 252 / horizon
    res, passed = {}, []
    corr_mom = None
    for name, desc in FACTORS.items():
        v = sp[name]
        if len(v["spread"]) < 12:
            res[name] = {"description": desc, "status": "too few periods"}
            continue
        cols = FULL if len(v["spread"]) >= 60 else SMALL
        F = compound_over(ff, cols, v["start"], v["end"])
        ok = ~np.isnan(F).any(axis=1)
        if ok.sum() < 12:
            res[name] = {"description": desc, "status": "factor data does not cover these dates"}
            continue
        y = v["spread"][ok]
        X = np.column_stack([np.ones(ok.sum()), F[ok]])
        beta, se, t = ols_nw(y, X)
        cut = float(tdist.ppf(level, max(1, len(y) - X.shape[1])))   # one-sided, small-sample t cutoff
        if name == "mom_12_1" and "mom" in cols:
            corr_mom = float(np.corrcoef(y, F[ok][:, cols.index("mom")])[0, 1])
        verdict = "ALPHA (clears the bar)" if t[0] > cut else ("NEGATIVE ALPHA" if t[0] < -cut else "NO PROVEN ALPHA")
        if t[0] > cut:
            passed.append(name)
        res[name] = {"description": desc, "periods": int(ok.sum()), "model": "FF5+mom" if cols == FULL else "reduced (too few periods): market, size, value, momentum",
                     "alpha_per_period_pct": round(float(beta[0]) * 100, 3), "alpha_per_year_pct": round(float(beta[0]) * ppy * 100, 2),
                     "alpha_t_stat": round(float(t[0]), 2), "verdict": verdict,
                     "exposures": {c: round(float(b), 2) for c, b in zip(cols, beta[1:])}}
    out = {"status": "ok", "horizon": horizon, "confidence_used_pct": round(level * 100, 2), "rules": res,
           "momentum_reproduction_corr": None if corr_mom is None else round(corr_mom, 2)}
    if corr_mom is not None and corr_mom <= 0.1:
        out["warning"] = ("Our 12-1 momentum spread does NOT correlate with Ken French's momentum factor, so our implementation "
                          "may not reproduce the published rule (or the universe is too small/short). Do not trust the rest.")
    out["plain"] = ("After removing the famous factors, " + (f"these rules still have alpha: {', '.join(passed)}." if passed
                    else "no rule has alpha that clears the bar.") + f" (bar: {round(level * 100, 2)}% confidence, one-sided)")
    if reg_id:
        try:
            from models.trading.shared import research_registry as rr
            rr.record_result(reg_id, out["plain"], bool(passed))
        except Exception:
            pass
    return out
