"""
Famous-factor scoreboard (2026-11-30, research only, places no orders, changes no engine).

Tests the well-known published stock rules on Predicta's own recorded bars:
  mom_12_1     12-month return skipping the last month (Jegadeesh-Titman momentum)
  mom_6_1      6-month return skipping the last month
  reversal_1m  last month's LOSERS bounce (short-term reversal)
  low_vol      calm stocks beat wild ones (low-volatility anomaly)
  near_high    stocks near their 52-week high keep going (George-Hwang)

Method: every `horizon` trading days (no overlap), rank all stocks by the rule,
buy the top fifth, short the bottom fifth, hold `horizon` days. Uses only bars
dated <= the rank day. Cost 10 bps per side on both legs. Reports the average
spread, a bootstrap 95% range over the periods, and how often it won.
"""
from __future__ import annotations
import numpy as np
import pandas as pd

COST_PER_SIDE = 0.0010
EXEC_LAG = 1   # rank at the close of day t, trade at the close of day t+1 (cannot trade a close you only just saw)
MIN_PRICE = 1.0
FACTORS = {
    "mom_12_1": "12-month winners keep winning (skip last month)",
    "mom_6_1": "6-month winners keep winning (skip last month)",
    "reversal_1m": "last month's losers bounce back",
    "low_vol": "calm stocks beat wild stocks",
    "near_high": "stocks near their 52-week high keep going",
}


def factor_scores(close: pd.DataFrame) -> dict[str, pd.DataFrame]:
    ret1 = close.pct_change(fill_method=None)
    return {
        "mom_12_1": close.shift(21) / close.shift(252) - 1,
        "mom_6_1": close.shift(21) / close.shift(126) - 1,
        "reversal_1m": -(close / close.shift(21) - 1),
        "low_vol": -ret1.rolling(60).std(),
        "near_high": close / close.rolling(252).max(),
    }


def _bootstrap(x: np.ndarray, n: int = 2000, seed: int = 7):
    rng = np.random.default_rng(seed)
    means = rng.choice(x, size=(n, len(x)), replace=True).mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def run_factor_test(bars: pd.DataFrame, horizon: int = 20, quantile: float = 0.2) -> dict:
    if bars is None or bars.empty:
        return {"status": "no data"}
    close = bars.pivot_table(index="bar_date", columns="symbol", values="close").sort_index()
    close = close.drop(columns=["SPY"], errors="ignore")
    close = close.loc[:, close.notna().sum() > 300]
    if close.shape[1] < 20:
        return {"status": "not enough stocks", "stocks": int(close.shape[1]),
                "hint": "run the 3-year backfill after the first Low Value scan builds the universe"}
    scores = factor_scores(close)
    fwd = close.shift(-(horizon + EXEC_LAG)) / close.shift(-EXEC_LAG) - 1   # enter t+lag, exit t+lag+h
    dates = close.index
    first = 260  # need 12 months of history for the longest rule
    picks = list(range(first, len(dates) - horizon - EXEC_LAG, horizon))
    if len(picks) < 8:
        return {"status": "not enough history", "periods": len(picks),
                "hint": "needs about 14+ months of bars; keep recording"}
    out = {}
    by_rule = {}
    for name, desc in FACTORS.items():
        sc = scores[name]
        spreads = []
        by_rule[name] = {}
        for i in picks:
            s = sc.iloc[i]
            r = fwd.iloc[i]
            ok = s.notna() & r.notna() & (close.iloc[i] >= MIN_PRICE)
            if ok.sum() < 20:
                continue
            s, r = s[ok], r[ok]
            k = max(1, int(len(s) * quantile))
            order = s.sort_values()
            long_ret = r[order.index[-k:]].mean()
            short_ret = r[order.index[:k]].mean()
            spreads.append(long_ret - short_ret - 4 * COST_PER_SIDE)
            by_rule[name][i] = spreads[-1]
        if len(spreads) < 8:
            out[name] = {"description": desc, "status": "too few periods"}
            continue
        x = np.array(spreads)
        lo, hi = _bootstrap(x)
        if lo > 0:
            verdict = "WORKS here (range above zero) - still needs forward proof"
        elif hi < 0:
            verdict = "WRONG WAY (range below zero)"
        else:
            verdict = "UNPROVEN (range includes zero)"
        out[name] = {
            "description": desc, "periods": int(len(x)),
            "avg_spread_pct": round(float(x.mean()) * 100, 2),
            "range_95_pct": [round(lo * 100, 2), round(hi * 100, 2)],
            "won_pct": round(float((x > 0).mean()) * 100, 1),
            "verdict": verdict,
        }
    multi = None
    names = [k for k in FACTORS if len(by_rule.get(k, {})) >= 8]
    if len(names) >= 2:
        common = sorted(set.intersection(*[set(by_rule[k]) for k in names]))
        if len(common) >= 8:
            from models.trading.horizon.multitest import reality_check, deflated_sharpe
            M = np.array([[by_rule[k][i] for k in names] for i in common])
            rc = reality_check(M)
            best = int(M.mean(axis=0).argmax())
            srs = M.mean(axis=0) / M.std(axis=0, ddof=1)
            multi = {"reality_check": rc, "best_rule": names[best],
                     "deflated_sharpe": deflated_sharpe(M[:, best], n_trials=len(names), trial_sharpes=srs)}
            multi["plain"] = (f"After admitting we tried {len(names)} rules, the best ({names[best]}) "
                              + ("still looks real" if rc.get("p_value", 1) < 0.05 else "could easily be luck")
                              + f" (Reality Check p={rc.get('p_value')}, deflated Sharpe prob={multi['deflated_sharpe'].get('deflated_sharpe_prob')}).")
    worked = [k for k, v in out.items() if str(v.get("verdict", "")).startswith("WORKS")]
    plain = (f"Tested {len(FACTORS)} famous rules on {close.shape[1]} stocks, {len(picks)} periods of {horizon} days. "
             + (f"Ones that cleared zero: {', '.join(worked)}. Treat as leads, not proof."
                if worked else "None clearly beat zero after costs on this history."))
    return {"status": "ok", "horizon": horizon, "stocks": int(close.shape[1]),
            "factors": out, "plain": plain, "multiple_testing": multi,
            "execution": f"rank at close of day t, enter at close of day t+{EXEC_LAG}",
            "caveat": "Survivorship bias and a short, one-regime history. These rules are old and crowded; "
                      "published edges shrink after publication."}


def factor_period_spreads(bars: pd.DataFrame, horizon: int = 20, quantile: float = 0.2):
    """Gross (before-cost) long-short spread per non-overlapping period for each rule.
    Returns {rule: {"start": [entry dates (rank day + EXEC_LAG)], "end": [last date of the hold], "spread": np.array}} or None."""
    close = bars.pivot_table(index="bar_date", columns="symbol", values="close").sort_index()
    close = close.drop(columns=["SPY"], errors="ignore")
    close = close.loc[:, close.notna().sum() > 300]
    if close.shape[1] < 20:
        return None
    scores = factor_scores(close)
    fwd = close.shift(-(horizon + EXEC_LAG)) / close.shift(-EXEC_LAG) - 1
    dates = list(close.index)
    picks = list(range(260, len(dates) - horizon - EXEC_LAG, horizon))
    out = {}
    for name in FACTORS:
        st, en, sp = [], [], []
        for i in picks:
            s_, r_ = scores[name].iloc[i], fwd.iloc[i]
            ok = s_.notna() & r_.notna() & (close.iloc[i] >= MIN_PRICE)
            if ok.sum() < 20:
                continue
            s_, r_ = s_[ok], r_[ok]
            k = max(1, int(len(s_) * quantile))
            order = s_.sort_values()
            st.append(dates[i + EXEC_LAG]); en.append(dates[i + EXEC_LAG + horizon])   # hold window (entry close, exit close]
            sp.append(r_[order.index[-k:]].mean() - r_[order.index[:k]].mean())
        out[name] = {"start": st, "end": en, "spread": np.array(sp)}
    return out
