"""
Volatility model shoot-out (2026-12-01, chunk 2 of the 'deeper, not bigger' plan). Research only, changes no engine.

Question (pre-registered in the research registry before running): does a HAR-style model (yesterday, last week,
last month of daily swings, the textbook volatility model) forecast the next h days' swing better than
'same as the last 20 days'? Also compared with EWMA (RiskMetrics, the simple GARCH-family model).

Swing measure: Parkinson estimator from daily high/low (uses the whole day's range, about 5x more efficient
than close-to-close); falls back to |return| when highs/lows are missing.
Walk-forward: retrain monthly on days older than the test month minus h (embargo), scored on all test days.
Honest ranges: split-conformal interval from the last 250 training days' errors; coverage is reported.
Verdict bar comes from the registry (Sidak), so it gets stricter as more tests are run.
"""
from __future__ import annotations
import numpy as np
import pandas as pd

LN2X4 = 4.0 * np.log(2.0)
EWMA_LAMBDA = 0.94
MIN_TRAIN_DAYS = 250
TEST_NAME = "Vol shoot-out: HAR vs EWMA vs 'same as last 20 days'"
HYPOTHESIS = "HAR forecasts next-h-day swing with lower average miss than 'same as last 20 days'"
METRIC = "paired monthly difference in mean absolute miss (vol level), bootstrap range over months"
PASS_RULE = "range of improvement vs last-20-days is above zero at the registry's Sidak confidence level"


def _daily_var(bars: pd.DataFrame):
    close = bars.pivot_table(index="bar_date", columns="symbol", values="close").sort_index()
    ret = close.pct_change(fill_method=None)
    if {"high", "low"} <= set(bars.columns) and bars[["high", "low"]].notna().any().all():
        hi = bars.pivot_table(index="bar_date", columns="symbol", values="high").sort_index()
        lo = bars.pivot_table(index="bar_date", columns="symbol", values="low").sort_index()
        var = (np.log(hi / lo) ** 2) / LN2X4
        var = var.where(var > 0).fillna(ret ** 2)
    else:
        var = ret ** 2
    return close, var.replace([np.inf, -np.inf], np.nan)


def build(bars: pd.DataFrame, h: int):
    close, var = _daily_var(bars)
    close = close.drop(columns=["SPY"], errors="ignore")
    var = var[close.columns]
    d = var
    w = var.rolling(5).mean()
    m = var.rolling(22).mean()
    base = var.rolling(20).mean()
    ew = var.ewm(alpha=1 - EWMA_LAMBDA, adjust=False).mean()
    fwd = var[::-1].rolling(h).mean()[::-1].shift(-1)   # mean variance over t+1..t+h
    lg = lambda x: np.log(np.sqrt(x.clip(lower=1e-10)))
    f = {"d": lg(d), "w": lg(w), "m": lg(m), "base": lg(base), "ewma": lg(ew), "y": lg(fwd)}
    long = pd.concat({k: v.stack(future_stack=True) if hasattr(v, "stack") else v for k, v in f.items()}, axis=1)
    long.index.names = ["bar_date", "symbol"]
    long = long.replace([np.inf, -np.inf], np.nan).dropna(subset=["d", "w", "m", "base", "ewma"])
    ok = (close.reindex(long.index.get_level_values(0))
          .values[np.arange(len(long)), [close.columns.get_loc(s) for s in long.index.get_level_values(1)]] >= 1.0)
    return long[ok]


def _bootstrap_ci(x: np.ndarray, level: float, n: int = 3000, seed: int = 11):
    rng = np.random.default_rng(seed)
    means = rng.choice(x, size=(n, len(x)), replace=True).mean(axis=1)
    a = (1 - level) / 2
    return float(np.percentile(means, 100 * a)), float(np.percentile(means, 100 * (1 - a)))


def run_har_test(bars: pd.DataFrame, horizon: int = 5, register: bool = True) -> dict:
    if bars is None or bars.empty:
        return {"status": "no data"}
    long = build(bars, horizon)
    if long.empty or long["y"].notna().sum() < 3000:
        return {"status": "not enough history", "hint": "run the 3-year backfill and wait for more days"}
    dates = sorted(long.index.get_level_values(0).unique())
    if len(dates) < MIN_TRAIN_DAYS + 60:
        return {"status": "not enough history", "days": len(dates)}
    reg_id, needed_pct = None, 95.0
    if register:
        try:
            from models.trading.shared import research_registry as rr
            rep = rr.registry_report()
            needed_pct = rep["needed_confidence_pct"]
            have = [t for t in rep["registered_tests"] if t["name"] == TEST_NAME]
            reg_id = have[0]["id"] if have else rr.register_test(TEST_NAME, HYPOTHESIS, METRIC, PASS_RULE)["id"]
        except Exception:
            pass
    level = needed_pct / 100.0
    months = pd.Series(dates).astype(str).str[:7]
    test_months = [m for m in months.unique() if (months < m).sum() >= MIN_TRAIN_DAYS + horizon]
    rows = []
    covered = []
    width = []
    X_cols = ["d", "w", "m"]
    for mo in test_months:
        mdays = [d for d, mm in zip(dates, months) if mm == mo]
        first = mdays[0]
        cutoff_i = dates.index(first) - horizon
        if cutoff_i < MIN_TRAIN_DAYS:
            continue
        train_days = set(dates[:cutoff_i])
        idx = long.index.get_level_values(0)
        tr = long[idx.isin(train_days) & long["y"].notna().values]
        te = long[idx.isin(set(mdays)) & long["y"].notna().values]
        if len(tr) < 3000 or te.empty:
            continue
        A = np.column_stack([np.ones(len(tr)), tr[X_cols].values])
        beta, *_ = np.linalg.lstsq(A, tr["y"].values, rcond=None)
        pred_tr = A @ beta
        recent = pd.Series(tr.index.get_level_values(0)).isin(set(dates[max(0, cutoff_i - 250):cutoff_i])).values
        resid = (tr["y"].values - pred_tr)[recent]
        lo_q, hi_q = np.quantile(resid, [0.10, 0.90])
        pred = np.column_stack([np.ones(len(te)), te[X_cols].values]) @ beta
        y = te["y"].values
        v = lambda z: np.exp(z)
        e_har = np.abs(v(pred) - v(y))
        e_base = np.abs(v(te["base"].values) - v(y))
        e_ewma = np.abs(v(te["ewma"].values) - v(y))
        covered.append(((y >= pred + lo_q) & (y <= pred + hi_q)).mean())
        width.append(float(np.mean(v(pred + hi_q) - v(pred + lo_q))))
        rows.append({"month": mo, "har": e_har.mean(), "base": e_base.mean(), "ewma": e_ewma.mean()})
    if len(rows) < 6:
        return {"status": "not enough test months", "months": len(rows),
                "hint": "needs about 14+ months of recorded bars"}
    df = pd.DataFrame(rows)
    out = {"status": "ok", "horizon": horizon, "months": len(df), "confidence_used_pct": needed_pct,
           "average_miss": {k: round(float(df[k].mean()), 6) for k in ("base", "har", "ewma")}, "models": {}}
    for k, label in (("har", "HAR"), ("ewma", "EWMA")):
        gain = (df["base"] - df[k]).values
        lo, hi = _bootstrap_ci(gain, level)
        pct = float(gain.mean() / df["base"].mean() * 100)
        verdict = "BETTER" if lo > 0 else ("WORSE" if hi < 0 else "SAME (can't tell apart)")
        out["models"][label] = {"better_than_last20_pct": round(pct, 2),
                                "gain_range": [round(lo, 6), round(hi, 6)], "verdict": verdict}
    out["interval_80"] = {"nominal": 0.80, "actual_coverage": round(float(np.mean(covered)), 3),
                          "avg_width_vol": round(float(np.mean(width)), 5)}
    har_v = out["models"]["HAR"]["verdict"]
    out["plain"] = (f"HAR vs 'same as last 20 days' over {len(df)} months: {har_v} "
                    f"({out['models']['HAR']['better_than_last20_pct']}% lower miss). "
                    f"EWMA: {out['models']['EWMA']['verdict']}. "
                    f"The 80% range held {round(float(np.mean(covered)) * 100)}% of the time.")
    if reg_id:
        try:
            from models.trading.shared import research_registry as rr
            rr.record_result(reg_id, out["plain"], har_v == "BETTER")
        except Exception:
            pass
    return out
