"""
Delisting-loss overlay (2026-12-02, chunk 6). Opt-in, research only, changes no engine.

A stock that is delisted stops printing bars, so every forward-return test silently DROPS its final h days, which
is usually the crash. That makes survivors look better than the full market. This adds one synthetic last bar for
each symbol the universe recorder saw go 'inactive': last close x (1 - loss). Default loss 30% (Shumway 1997 used
about -30% for NYSE/AMEX and -55% for NASDAQ performance delistings). It is an ASSUMPTION: Alpaca does not say why a
stock went inactive, and acquisitions usually end near the deal price, so 30% overstates those. Always compare the
result with loss=0 and treat the gap as the size of the survivorship effect.
"""
import pandas as pd
from datetime import date, timedelta

from db.database import get_db


def inactive_symbols() -> dict:
    with get_db() as conn:
        try:
            return {r["symbol"]: r["inactive_since"] for r in conn.execute(
                "SELECT symbol, inactive_since FROM universe_members WHERE status='inactive'")}
        except Exception:
            return {}


def apply_delisting_losses(bars: pd.DataFrame, loss: float = 0.30, inactive: dict | None = None) -> pd.DataFrame:
    if bars is None or bars.empty or loss <= 0:
        return bars
    inactive = inactive_symbols() if inactive is None else inactive
    extra = []
    for sym, since in inactive.items():
        sub = bars[bars["symbol"] == sym]
        if sub.empty:
            continue
        last = sub.sort_values("bar_date").iloc[-1]
        d_last = date.fromisoformat(str(last["bar_date"])[:10])
        d_new = d_last + timedelta(days=1)
        while d_new.weekday() >= 5:
            d_new += timedelta(days=1)
        if since and str(since)[:10] > d_new.isoformat():
            d_new = date.fromisoformat(str(since)[:10])
        px = float(last["close"]) * (1 - loss)
        row = {c: None for c in bars.columns}
        row.update({"symbol": sym, "bar_date": d_new.isoformat(), "open": px, "high": px, "low": px, "close": px,
                    "volume": 0})
        extra.append(row)
    if not extra:
        return bars
    return pd.concat([bars, pd.DataFrame(extra)[bars.columns]], ignore_index=True)
