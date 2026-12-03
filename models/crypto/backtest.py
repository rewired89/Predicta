"""
Crypto Version 1 test (2026-12-03). Research only, places NO orders, spot only, no leverage, BTC and ETH.

Pre-registered question (goal B, chosen by the user): does 'hold when the last completed daily close is above its 200-day
average, otherwise cash' give SMALLER DROPS than buy-and-hold without giving up much return, after fees (and taxes)?

Rules written before any result:
 - Signal at 00:00 UTC from the last COMPLETED daily close. Trade at the open of the first hourly bar starting 1 hour or more
   after that moment (never the signal close). If no hourly data exists, falls back to the next daily open and says so.
 - Costs 20 bps per side (also 50). Same starting cash, same entry cost for the buy-and-hold benchmark.
 - Development period = first 70% of the evaluable days. The last 30% is a HOLDOUT that can be opened exactly once.
 - PASS (per coin, at both 20 and 50 bps, development period): strategy max drawdown <= 75% of buy-and-hold's AND strategy
   CAGR >= buy-and-hold CAGR minus 5 percentage points AND at least 6 trades. Overall PASS needs BTC and ETH both to pass.
 - No optimisation: 200 days is fixed. The vol-scaled variant is a SEPARATE registered test (single fixed target, never tuned).
"""
from __future__ import annotations
import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from db.database import get_db

SMA_DAYS = 200
DEV_FRACTION = 0.70
DD_RATIO_MAX = 0.75
CAGR_GAP_MAX = 0.05
MIN_TRADES = 6
VOL_TARGET_ANN = 0.50       # fixed in advance, never tuned
VOL_MIN_STEP = 0.10         # only rebalance a fractional weight when it moves by at least this
EWMA_LAMBDA = 0.94
SHORT_TAX, LONG_TAX = 0.32, 0.15   # EXAMPLE US rates for the tax line; the user must replace them with her own

NAMES = {
    "plain": "Crypto B: 200-day trend vs buy-and-hold (BTC, ETH)",
    "vol_scaled": "Crypto B2: 200-day trend with swing-size scaling (BTC, ETH)",
}
HYP = {
    "plain": "Holding only above the 200-day average gives smaller max drawdown than buy-and-hold without losing much return",
    "vol_scaled": "Scaling the position down when swings are large (fixed 50% annual vol target) further reduces drawdown without losing much return",
}
RULE = ("Per coin at 20 and 50 bps, development period: max drawdown <= 75% of buy-and-hold AND CAGR >= buy-and-hold - 5 points "
        "AND >= 6 trades; BTC and ETH must both pass. Holdout opened once.")


def max_drawdown(eq: np.ndarray) -> float:
    peak = np.maximum.accumulate(eq)
    return float(np.min(eq / peak - 1.0))


def _cagr(end_over_start: float, n_days: int) -> float:
    return float(end_over_start ** (365.0 / max(n_days, 1)) - 1.0)


def simulate(close: np.ndarray, exec_px: np.ndarray, target: np.ndarray, s: int, e: int, cost: float) -> dict:
    """Daily engine over days s..e inclusive. target[d] = weight to hold DURING day d (decided from data up to d-1).
    exec_px[d] = price at which any change on day d is made. Cash earns nothing. Returns equity (starts at 1.0 the day before s)."""
    eq, w_prev, trades = 1.0, 0.0, 0
    eqs, ws, events = [], [], []
    for d in range(s, e + 1):
        w_new = float(target[d])
        cp, cl, ex = close[d - 1], close[d], exec_px[d]
        if abs(w_new - w_prev) > 1e-12:
            eq *= (1 + w_prev * (ex / cp - 1))
            eq *= (1 - cost * abs(w_new - w_prev))
            eq *= (1 + w_new * (cl / ex - 1))
            trades += 1
            events.append((len(eqs), "in" if w_new > w_prev else "out", eq))
        else:
            eq *= (1 + w_new * (cl / cp - 1))
        w_prev = w_new
        eqs.append(eq)
        ws.append(w_new)
    return {"equity": np.array(eqs), "weights": np.array(ws), "trades": trades, "events": events}


def after_tax(equity: np.ndarray, weights: np.ndarray, events: list, short=SHORT_TAX, long=LONG_TAX, years=None) -> float:
    """Whole-position round trips. Each round trip is short-term (<365 days) or long-term. Within a calendar year the gains and
    losses are NETTED and tax is paid when the year closes (at the next year's first exit, or at the end); a net loss carries
    forward against later gains. Open position at the end is treated as sold. Simplifications: no $3,000 loss deduction, no state
    tax, whole-weight (0/1) strategies only. `years` = calendar year of each day index (None = everything counts as one year)."""
    scale, carry = 1.0, 0.0
    seq = list(events)
    if len(weights) and weights[-1] > 0:
        seq.append((len(equity) - 1, "out", float(equity[-1])))
    entry, cur_year, sg, lg = None, None, 0.0, 0.0

    def settle(eq_now):
        nonlocal scale, carry, sg, lg
        gs, gl = sg, lg
        if gs < 0 < gl:
            gl, gs = max(0.0, gl + gs), 0.0
        elif gl < 0 < gs:
            gs, gl = max(0.0, gs + gl), 0.0
        net = gs + gl
        if net < 0 or (gs <= 0 and gl <= 0):
            carry += -(gs + gl) if (gs + gl) < 0 else 0.0
            tax = 0.0
        else:
            use = min(carry, net)
            carry -= use
            frac = (net - use) / net if net > 0 else 0.0
            tax = (short * gs + long * gl) * frac
        sg, lg = 0.0, 0.0
        if tax > 0 and eq_now > 0:
            tax = min(tax, 0.95 * eq_now * scale)          # tax can never exceed what is left
            scale *= 1 - tax / (eq_now * scale)

    for idx, kind, eq_pre in seq:
        y = None if years is None else int(years[min(idx, len(years) - 1)])
        if cur_year is not None and y != cur_year:
            settle(eq_pre)
        cur_year = y
        if kind == "in":
            entry = (idx, eq_pre, scale)
        elif entry is not None:
            i0, e0, sc0 = entry
            gain = (eq_pre - e0) * sc0
            if idx - i0 >= 365:
                lg += gain
            else:
                sg += gain
            entry = None
    settle(float(equity[-1]))
    return float(equity[-1] * scale)


def metrics(res: dict, n_days: int, tax: bool = True, years=None) -> dict:
    eq = res["equity"]
    daily = np.diff(np.r_[1.0, eq]) / np.r_[1.0, eq][:-1]
    out = {"cagr_pct": round(_cagr(eq[-1], n_days) * 100, 2), "max_drawdown_pct": round(max_drawdown(np.r_[1.0, eq]) * 100, 2),
           "sharpe": round(float(daily.mean() / daily.std(ddof=1) * np.sqrt(365)) if daily.std(ddof=1) > 0 else 0.0, 2),
           "trades": int(res["trades"]), "time_invested_pct": round(float(np.mean(res["weights"] > 0)) * 100, 1),
           "final_multiple": round(float(eq[-1]), 3)}
    if tax:
        at = after_tax(eq, res["weights"], res["events"], years=years)
        out["after_tax_cagr_pct"] = round(_cagr(at, n_days) * 100, 2)
    return out


def _ewma_vol_ann(close: np.ndarray) -> np.ndarray:
    r = np.r_[np.nan, np.diff(np.log(close))]
    var = np.full(len(close), np.nan)
    v = np.nan
    for i in range(1, len(close)):
        v = r[i] ** 2 if np.isnan(v) else EWMA_LAMBDA * v + (1 - EWMA_LAMBDA) * r[i] ** 2
        var[i] = v
    return np.sqrt(var * 365)


def build_targets(close: np.ndarray, variant: str, sma_days: int = SMA_DAYS) -> np.ndarray:
    """target[d] is decided with information up to the END of day d-1 only."""
    n = len(close)
    sma = pd.Series(close).rolling(sma_days).mean().to_numpy()
    sig = close > sma                      # known at end of day i
    sig[np.isnan(sma)] = False
    vol = _ewma_vol_ann(close)
    tgt = np.zeros(n)
    w = 0.0
    for d in range(1, n):
        i = d - 1
        if not sig[i]:
            w = 0.0
        elif variant == "vol_scaled":
            cand = 1.0 if np.isnan(vol[i]) or vol[i] <= 0 else min(1.0, VOL_TARGET_ANN / vol[i])
            if w == 0.0 or abs(cand - w) >= VOL_MIN_STEP:
                w = cand
        else:
            w = 1.0
        tgt[d] = w
    return tgt


def exec_prices(daily: pd.DataFrame, hourly: pd.DataFrame | None) -> tuple[np.ndarray, np.ndarray]:
    """Price for a change on day d: open of the hourly bar starting 01:00 UTC on day d (signal is at 00:00); falls back to the
    daily open of day d. Returns (prices, boolean mask of days that used a real hourly open)."""
    ex = daily["open"].to_numpy(dtype=float).copy()
    used = np.zeros(len(ex), dtype=bool)
    if hourly is not None and not hourly.empty:
        h = hourly.set_index("ts")["open"]
        for i, t in enumerate(daily["ts"]):
            key = t + pd.Timedelta(hours=1)
            if key in h.index:
                ex[i] = float(h.loc[key])
                used[i] = True
    return ex, used


def _holdout_state(key: str):
    with get_db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS crypto_holdout_log (test_key TEXT PRIMARY KEY, run_at TEXT NOT NULL, result_json TEXT NOT NULL)")
        r = conn.execute("SELECT run_at, result_json FROM crypto_holdout_log WHERE test_key=?", (key,)).fetchone()
    return (r["run_at"], json.loads(r["result_json"])) if r else None


def _holdout_save(key: str, result: dict):
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO crypto_holdout_log (test_key, run_at, result_json) VALUES (?,?,?)",
                     (key, datetime.now(timezone.utc).isoformat(), json.dumps(result, default=str)))


def run_trend_test(daily: pd.DataFrame, hourly: pd.DataFrame | None, coin: str, variant: str = "plain",
                   cost_bps: float = 20.0, holdout: bool = False, register: bool = True, tax: bool = True) -> dict:
    if daily is None or daily.empty or len(daily) < SMA_DAYS + 400:
        return {"status": "not enough history", "have_days": 0 if daily is None else len(daily),
                "hint": "run POST /trade/crypto/backfill first (about 8 years of daily bars are available from Coinbase)"}
    daily = daily.sort_values("ts").reset_index(drop=True)
    close = daily["close"].to_numpy(dtype=float)
    ex, hourly_used = exec_prices(daily, hourly)
    first_ok = SMA_DAYS + 1
    if hourly is not None and not hourly.empty:   # every trade needs a real hourly open
        hts = hourly["ts"].min()
        first_h = int(daily["ts"].searchsorted(hts, side="left")) + 1     # both tz-aware UTC
        first_ok = max(first_ok, first_h)
    n_eval = len(close) - first_ok
    if n_eval < 400:
        return {"status": "not enough history for a test after the 200-day warm-up (and hourly start)", "evaluable_days": n_eval}
    split = first_ok + int(n_eval * DEV_FRACTION)
    s, e = (split, len(close) - 1) if holdout else (first_ok, split - 1)
    key = f"{variant}:{coin}"
    if holdout:
        prior = _holdout_state(key)
        if prior:
            return {"status": "holdout already opened", "opened_at": prior[0], "result_then": prior[1]}
    reg_id = None
    if register:
        try:
            from models.trading.shared import research_registry as rr
            rep = rr.registry_report()
            have = [t for t in rep["registered_tests"] if t["name"] == NAMES[variant]]
            reg_id = have[0]["id"] if have else rr.register_test(NAMES[variant], HYP[variant], "max drawdown vs buy-and-hold, CAGR gap", RULE)["id"]
        except Exception:
            pass
    gap = np.abs(ex[s:e + 1] / close[s - 1:e] - 1.0)
    gap_p95 = float(np.percentile(gap[hourly_used[s:e + 1]], 95)) if hourly_used[s:e + 1].any() else 0.0
    if gap_p95 > 0.15:
        return {"status": "hourly and daily prices disagree (95th percentile gap " + f"{gap_p95 * 100:.0f}%)",
                "hint": "the two series come from different venues or one is wrong; check the saved data before trusting any result"}
    tgt = build_targets(close, variant)
    n_days = e - s + 1
    out = {"status": "ok", "coin": coin, "variant": variant, "period": "HOLDOUT (opened once)" if holdout else "development",
           "from": str(daily["ts"].iloc[s].date()), "to": str(daily["ts"].iloc[e].date()), "days": n_days,
           "hourly_exec_share_pct": round(float(hourly_used[s:e + 1].mean()) * 100, 1),
           "hourly_vs_daily_gap_p95_pct": round(gap_p95 * 100, 2), "registry_id": reg_id, "results": {}}
    ok_all = True
    for bps in (cost_bps, 50.0) if cost_bps != 50.0 else (50.0,):
        cost = bps / 1e4
        st = simulate(close, ex, tgt, s, e, cost)
        bh = simulate(close, ex, np.ones(len(close)), s, e, cost)
        # buy-and-hold pays its entry cost only (it never exits)
        yrs = daily["ts"].dt.year.to_numpy()[s:e + 1]
        m_s = metrics(st, n_days, tax=tax and variant == "plain", years=yrs)
        m_b = metrics(bh, n_days, tax=tax, years=yrs)
        passed = abs(m_s["max_drawdown_pct"]) <= DD_RATIO_MAX * abs(m_b["max_drawdown_pct"])
        passed = passed and (m_s["cagr_pct"] >= m_b["cagr_pct"] - CAGR_GAP_MAX * 100) and m_s["trades"] >= MIN_TRADES
        ok_all = ok_all and passed
        out["results"][f"{int(bps)}bps"] = {"strategy": m_s, "buy_and_hold": m_b, "passes_B": bool(passed)}
    out["passes_B_both_costs"] = bool(ok_all)
    few = out["results"][f"{int(cost_bps)}bps"]["strategy"]["trades"] < MIN_TRADES
    out["plain"] = (f"{coin}, {out['period']}: " + ("too few trades to say anything (UNPROVEN). " if few else "")
                    + ("passes the goal-B rule at both cost levels." if ok_all else "does NOT pass the goal-B rule at both cost levels."))
    if holdout:
        _holdout_save(key, out)
        if reg_id:
            try:
                from models.trading.shared import research_registry as rr
                rr.record_result(reg_id, out["plain"], ok_all)
            except Exception:
                pass
    return out
