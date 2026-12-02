"""
Execution-cost measurement (2026-12-01, chunk 3 of the 'deeper, not bigger' plan). Read-only, changes no engine.

Every backtest here charges 10 bps per side. This records the REAL bid/ask spread of the stocks Predicta trades
(during regular hours only, so stale after-hours quotes don't pollute it) and reports, by price bucket, what a
round trip actually costs, so the 10 bps assumption is checked, not trusted.

Caveat: Alpaca's free feed is IEX only (one exchange), whose top-of-book is often wider than the true national
best bid/offer, so these spreads are an UPPER bound on what a retail order really pays.
"""
import logging
from datetime import datetime, timezone

import numpy as np
import requests

from db.database import get_db

log = logging.getLogger("exec_cost")
ASSUMED_PER_SIDE_BPS = 10.0
BUCKETS = [("under $2", 0, 2), ("$2-5", 2, 5), ("$5-10", 5, 10), ("$10-20", 10, 20), ("over $20", 20, 1e9)]
_DDL = """CREATE TABLE IF NOT EXISTS quote_spread_log (
    id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, taken_at TEXT NOT NULL, bid REAL NOT NULL, ask REAL NOT NULL,
    mid REAL NOT NULL, spread_bps REAL NOT NULL, quote_ts TEXT)"""


_DDL_SLIP = """CREATE TABLE IF NOT EXISTS fill_slippage (
    id INTEGER PRIMARY KEY, trade_id INTEGER UNIQUE, engine TEXT, symbol TEXT NOT NULL, side TEXT, qty REAL,
    signal_price REAL NOT NULL, fill_price REAL NOT NULL, cost_bps REAL NOT NULL, recorded_at TEXT NOT NULL)"""


_SLIP_EXTRA = ("decision_time TEXT", "submitted_at TEXT", "filled_at TEXT", "source TEXT")


def _ensure(conn):
    conn.execute(_DDL)
    conn.execute(_DDL_SLIP)
    have = {r["name"] for r in conn.execute("PRAGMA table_info(fill_slippage)")}
    for col in _SLIP_EXTRA:
        if col.split()[0] not in have:
            conn.execute(f"ALTER TABLE fill_slippage ADD COLUMN {col}")


def record_slippage(trade_id, engine, symbol, side, qty, signal_price, fill_price,
                    decision_time=None, submitted_at=None, filled_at=None, source="open_reconcile") -> bool:
    """Gap between the price shown when the idea was made (decision price) and the real fill. Positive = cost to us.
    Kept separately: decision price + time, order submission time, fill price + time. (The quote at the moment of
    submission is NOT captured: that needs a snapshot inside the order call, not done.)
    Called once per trade (UNIQUE trade_id) from the fill reconciler; never raises."""
    try:
        if not signal_price or not fill_price or signal_price <= 0:
            return False
        sgn = -1.0 if str(side).lower() in ("short", "sell", "sell_short") else 1.0
        bps = sgn * (fill_price - signal_price) / signal_price * 1e4
        with get_db() as conn:
            _ensure(conn)
            cur = conn.execute("INSERT OR IGNORE INTO fill_slippage (trade_id,engine,symbol,side,qty,signal_price,fill_price,cost_bps,recorded_at,"
                               "decision_time,submitted_at,filled_at,source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (trade_id, engine, symbol, side, qty, signal_price, fill_price, bps, datetime.now(timezone.utc).isoformat(),
                                decision_time, submitted_at, filled_at, source))
            return cur.rowcount > 0
    except Exception as e:
        log.warning(f"[SLIP] not recorded: {e}")
        return False


def record_slippage_for_closed(engine: str, get_order) -> dict:
    """Entry fills for real trades that closed (or were never reconciled while open). Without this the measurement only
    sees trades still open at an exit check, which is a biased sample. Recoverable only while the stored entry price is
    still the decision price (it differs from the real fill); once overwritten the decision price is gone."""
    done = skipped = 0
    with get_db() as conn:
        _ensure(conn)
        rows = [dict(r) for r in conn.execute(
            "SELECT t.id, t.symbol, t.side, t.entry_price, t.qty, t.entry_time, t.alpaca_order_id FROM intraday_trades t "
            "WHERE t.engine=? AND t.is_hypothetical=0 AND t.alpaca_order_id IS NOT NULL "
            "AND t.id NOT IN (SELECT trade_id FROM fill_slippage WHERE trade_id IS NOT NULL)", (engine,))]
    for r in rows:
        try:
            o = get_order(r["alpaca_order_id"])
            if not isinstance(o, dict) or o.get("status") != "filled":
                continue
            px = float(o.get("filled_avg_price") or 0)
            if px <= 0:
                continue
            if abs(px - (r["entry_price"] or 0)) <= 0.005:
                skipped += 1          # entry already equals the fill: decision price no longer recoverable
                continue
            if record_slippage(r["id"], engine, r["symbol"], r["side"], float(o.get("filled_qty") or r["qty"] or 0),
                               r["entry_price"], px, r["entry_time"], o.get("submitted_at"), o.get("filled_at"), "closed_or_late"):
                done += 1
        except Exception as e:
            log.warning(f"[SLIP] closed-trade pass failed for {r['id']}: {e}")
    return {"recorded": done, "unrecoverable": skipped}


def slippage_report() -> dict:
    with get_db() as conn:
        _ensure(conn)
        rows = [dict(r) for r in conn.execute("SELECT engine, cost_bps FROM fill_slippage")]
    if len(rows) < 5:
        return {"status": "too few real fills", "fills": len(rows)}
    v = np.array([r["cost_bps"] for r in rows])
    by = {}
    for r in rows:
        by.setdefault(r["engine"], []).append(r["cost_bps"])
    return {"status": "ok", "fills": len(v), "average_cost_bps": round(float(v.mean()), 1), "median_cost_bps": round(float(np.median(v)), 1),
            "by_engine": {k: {"fills": len(x), "average_cost_bps": round(float(np.mean(x)), 1)} for k, x in by.items()},
            "caveat": "Includes the age of the signal price (a price from the close can be many hours old at the next fill), not only the trading cost."}


def in_regular_hours(now_utc=None) -> bool:
    try:
        from zoneinfo import ZoneInfo
        now = (now_utc or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York"))
    except Exception:
        return False
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return 10 * 60 <= minutes <= 15 * 60 + 30   # skip the volatile open and close


def _fetch_snapshots(symbols: list) -> dict:
    from fetchers.alpaca import DATA_BASE_URL, _headers
    out = {}
    for i in range(0, len(symbols), 100):
        chunk = symbols[i:i + 100]
        try:
            r = requests.get(f"{DATA_BASE_URL}/v2/stocks/snapshots", headers=_headers(),
                             params={"symbols": ",".join(chunk), "feed": "iex"}, timeout=30)
            r.raise_for_status()
            out.update(r.json())
        except Exception as e:
            log.warning(f"[SPREAD] chunk failed: {e}")
    return out


def _symbols() -> list:
    syms = set()
    try:
        from fetchers.market_data_recorder import _universe
        syms |= set(_universe())
    except Exception:
        pass
    with get_db() as conn:
        for r in conn.execute("SELECT DISTINCT symbol FROM intraday_trades WHERE exit_time IS NULL"):
            syms.add(r["symbol"])
    return sorted(s for s in syms if s)


def record_spreads(symbols=None, force: bool = False, now_utc=None) -> dict:
    if not force and not in_regular_hours(now_utc):
        return {"status": "skipped (outside regular hours, quotes would be stale)"}
    symbols = symbols or _symbols()
    snaps = _fetch_snapshots(symbols)
    now = (now_utc or datetime.now(timezone.utc)).isoformat()
    rows = []
    for sym, s in snaps.items():
        q = (s or {}).get("latestQuote") or {}
        bid, ask = q.get("bp") or 0, q.get("ap") or 0
        if bid <= 0 or ask <= 0 or ask < bid:
            continue
        mid = (bid + ask) / 2
        rows.append((sym, now, bid, ask, mid, (ask - bid) / mid * 1e4, q.get("t")))
    with get_db() as conn:
        _ensure(conn)
        conn.executemany("INSERT INTO quote_spread_log (symbol,taken_at,bid,ask,mid,spread_bps,quote_ts) VALUES (?,?,?,?,?,?,?)", rows)
    return {"status": "ok", "asked": len(symbols), "stored": len(rows)}


def report() -> dict:
    with get_db() as conn:
        _ensure(conn)
        rows = [dict(r) for r in conn.execute("SELECT symbol, mid, spread_bps FROM quote_spread_log")]
        try:
            ideas = [dict(r) for r in conn.execute(
                "SELECT symbol, side, engine, entry_price, target1_price FROM intraday_trades "
                "WHERE exit_time IS NULL AND engine IN ('low_value','automaton','high_value')")]
        except Exception:
            ideas = []
    if len(rows) < 30:
        return {"status": "too few quotes", "quotes": len(rows),
                "hint": "quotes are recorded hourly 10:00-15:30 New York time on trading days"}
    buckets = []
    for name, lo, hi in BUCKETS:
        v = np.array([r["spread_bps"] for r in rows if lo <= r["mid"] < hi])
        if len(v) < 5:
            continue
        med = float(np.median(v))
        buckets.append({"price": name, "quotes": int(len(v)), "median_round_trip_bps": round(med, 1),
                        "p90_round_trip_bps": round(float(np.percentile(v, 90)), 1),
                        "assumed_round_trip_bps": 2 * ASSUMED_PER_SIDE_BPS,
                        "verdict": "assumption too LOW" if med > 2 * ASSUMED_PER_SIDE_BPS else "assumption OK"})
    last = {}
    for r in rows:
        last[r["symbol"]] = r["spread_bps"]
    checked = []
    for t in ideas:
        sp = last.get(t["symbol"])
        if sp is None or not t["entry_price"] or not t["target1_price"]:
            continue
        target_bps = abs(t["target1_price"] - t["entry_price"]) / t["entry_price"] * 1e4
        checked.append({"symbol": t["symbol"], "engine": t["engine"], "round_trip_bps": round(sp, 1),
                        "target_bps": round(target_bps), "cost_share_of_target_pct": round(sp / target_bps * 100, 1)})
    worst = sorted(checked, key=lambda x: -x["cost_share_of_target_pct"])[:10]
    too_low = [b for b in buckets if b["verdict"] == "assumption too LOW"]
    return {
        "status": "ok", "quotes": len(rows), "buckets": buckets, "open_ideas_cost_check": worst,
        "plain": ("Real spreads are wider than the 10 bps per side the backtests assume for: "
                  + ", ".join(b["price"] for b in too_low) + ". Earlier results are too optimistic for those stocks.")
        if too_low else "Measured spreads are within the 10 bps per side the backtests assume.",
        "caveat": "Free IEX-only quotes are often wider than the true national best bid/offer, so these are an upper bound.",
        "real_fills": slippage_report(),
    }
