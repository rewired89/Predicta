"""
Crypto learning calculators (2026-12-03). Pure arithmetic on recorded prices, no predictions, no orders.
"""
from __future__ import annotations
import numpy as np
import pandas as pd


def dca_vs_lump(close: np.ndarray, monthly: float, months: int, fee_bps: float = 20.0, step_days: int = 30, start_every: int = 30) -> dict:
    """Every rolling start date: invest `monthly` every 30 days for `months` months (DCA) vs the same total at once on day one (lump).
    Both are held to the same end day, months*30 days after the start. Fees on every purchase."""
    n = len(close)
    horizon = months * step_days
    fee = fee_bps / 1e4
    rows = []
    for s in range(0, n - horizon, start_every):
        end_px = close[s + horizon]
        shares_dca = sum(monthly * (1 - fee) / close[s + k * step_days] for k in range(months))
        total = monthly * months
        shares_lump = total * (1 - fee) / close[s]
        # worst point the DCA holder would have seen: value divided by money put in so far
        worst, sh = 1e9, monthly * (1 - fee) / close[s]
        for d in range(1, horizon + 1):
            k = d // step_days
            if d % step_days == 0 and k < months:
                sh += monthly * (1 - fee) / close[s + d]
            put = monthly * min(months, 1 + k)
            worst = min(worst, sh * close[s + d] / put)
        rows.append((shares_dca * end_px, shares_lump * end_px, total, worst))
    if not rows:
        return {"status": "not enough history for that window"}
    a = np.array(rows)
    dca, lump, total, worst = a[:, 0], a[:, 1], a[:, 2], a[:, 3]
    return {
        "status": "ok", "windows_tested": len(rows), "total_put_in": float(total[0]),
        "dca_beats_lump_pct": round(float((dca > lump).mean()) * 100, 1),
        "median_final_dca": round(float(np.median(dca)), 0), "median_final_lump": round(float(np.median(lump)), 0),
        "worst_final_dca_pct_of_put_in": round(float((dca / total).min()) * 100, 0),
        "worst_final_lump_pct_of_put_in": round(float((lump / total).min()) * 100, 0),
        "best_final_dca_pct_of_put_in": round(float((dca / total).max()) * 100, 0),
        "worst_moment_dca_pct_of_put_in": round(float(worst.min()) * 100, 0),
        "windows_ending_below_put_in_dca_pct": round(float((dca < total).mean()) * 100, 1),
        "windows_ending_below_put_in_lump_pct": round(float((lump < total).mean()) * 100, 1),
        "plain": ("Spreading buys over time was ahead of buying all at once in "
                  f"{round(float((dca > lump).mean()) * 100)}% of the {len(rows)} starting dates tested. "
                  "In a market that mostly rose, buying early usually wins; spreading mainly lowers the regret of a bad start date."),
    }


def drawdowns(ts: pd.Series, close: np.ndarray, top: int = 6) -> list:
    """Largest peak-to-trough falls (non-overlapping) with dates and days to recover."""
    peak, peak_i = close[0], 0
    out = []
    i = 0
    n = len(close)
    while i < n:
        if close[i] >= peak:
            peak, peak_i = close[i], i
            i += 1
            continue
        # a fall has started from peak_i; run until a new high
        j, trough, trough_i = i, close[i], i
        while j < n and close[j] < peak:
            if close[j] < trough:
                trough, trough_i = close[j], j
            j += 1
        out.append({"peak_date": str(ts.iloc[peak_i].date()), "trough_date": str(ts.iloc[trough_i].date()),
                    "fall_pct": round((trough / peak - 1) * 100, 1),
                    "days_peak_to_trough": int(trough_i - peak_i),
                    "recovered_date": str(ts.iloc[j].date()) if j < n else None,
                    "days_to_recover": int(j - trough_i) if j < n else None})
        i = j
    return sorted(out, key=lambda x: x["fall_pct"])[:top]
