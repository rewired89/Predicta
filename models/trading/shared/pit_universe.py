"""
Point-in-time universe recorder (2026-12-02, chunk 5 of the 'deeper, not bigger' plan). Read-only, changes no engine.

Survivorship bias: every test so far uses stocks that exist TODAY, so companies that failed or were delisted along
the way are missing and results look better than reality. Free sources can't give us the past, so this starts
recording the truth going forward: every day, which US stocks are listed, which just appeared, which just
vanished or went inactive (delisted). After a few months, tests can be redone on 'what was investable on day X'.
Forward-only: history before the first snapshot is NOT recoverable here (that needs paid data like CRSP/Norgate).
"""
import logging
from datetime import datetime, timezone

import requests

from db.database import get_db

log = logging.getLogger("pit_universe")
_DDL = """CREATE TABLE IF NOT EXISTS universe_members (
    symbol TEXT PRIMARY KEY, name TEXT, exchange TEXT, status TEXT NOT NULL, tradable INTEGER, shortable INTEGER,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, baseline INTEGER NOT NULL DEFAULT 0, inactive_since TEXT);
CREATE TABLE IF NOT EXISTS universe_events (id INTEGER PRIMARY KEY, day TEXT NOT NULL, symbol TEXT NOT NULL, event TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS universe_snapshot_log (day TEXT PRIMARY KEY, n_active INTEGER, n_inactive INTEGER, baseline INTEGER)"""


def _ensure(conn):
    for s in _DDL.split(";"):
        conn.execute(s)


def _fetch_assets(status: str) -> list:
    from fetchers.alpaca import PAPER_BASE_URL, _headers
    r = requests.get(f"{PAPER_BASE_URL}/v2/assets", headers=_headers(),
                     params={"status": status, "asset_class": "us_equity"}, timeout=60)
    r.raise_for_status()
    data = r.json()
    return data if isinstance(data, list) else []


def snapshot(day: str | None = None, fetch=None) -> dict:
    day = day or datetime.now(timezone.utc).date().isoformat()
    fetch = fetch or _fetch_assets
    with get_db() as conn:
        _ensure(conn)
        if conn.execute("SELECT 1 FROM universe_snapshot_log WHERE day=?", (day,)).fetchone():
            return {"status": "already recorded", "day": day}
    try:
        active = [a for a in fetch("active") if a.get("symbol") and a.get("exchange") != "OTC"]
        inactive = [a for a in fetch("inactive") if a.get("symbol") and a.get("exchange") != "OTC"]
    except Exception as e:
        return {"status": "failed", "error": f"{type(e).__name__}: {e}"[:200]}
    if len(active) < 100:   # an empty/partial answer must never look like 'everything was delisted'
        return {"status": "refused (answer too small to trust)", "active": len(active)}
    act = {a["symbol"]: a for a in active}
    ina = {a["symbol"]: a for a in inactive}
    events = {"added": 0, "removed": 0, "returned": 0}
    with get_db() as conn:
        known = {r["symbol"]: dict(r) for r in conn.execute("SELECT * FROM universe_members")}
        baseline = 0 if known else 1
        for sym, a in act.items():
            row = (a.get("name"), a.get("exchange"), int(bool(a.get("tradable"))), int(bool(a.get("shortable"))))
            if sym not in known:
                conn.execute("INSERT INTO universe_members (symbol,name,exchange,status,tradable,shortable,first_seen,last_seen,baseline) "
                             "VALUES (?,?,?,?,?,?,?,?,?)", (sym, row[0], row[1], "active", row[2], row[3], day, day, baseline))
                if not baseline:
                    conn.execute("INSERT INTO universe_events (day,symbol,event) VALUES (?,?,?)", (day, sym, "added"))
                    events["added"] += 1
            else:
                was_inactive = known[sym]["status"] != "active"
                conn.execute("UPDATE universe_members SET status='active', name=?, exchange=?, tradable=?, shortable=?, last_seen=?, inactive_since=NULL WHERE symbol=?",
                             (row[0], row[1], row[2], row[3], day, sym))
                if was_inactive:
                    conn.execute("INSERT INTO universe_events (day,symbol,event) VALUES (?,?,?)", (day, sym, "returned"))
                    events["returned"] += 1
        for sym, k in known.items():
            if k["status"] == "active" and sym not in act:
                conn.execute("UPDATE universe_members SET status=?, inactive_since=? WHERE symbol=?",
                             ("inactive" if sym in ina else "missing", day, sym))
                conn.execute("INSERT INTO universe_events (day,symbol,event) VALUES (?,?,?)",
                             (day, sym, "removed_inactive" if sym in ina else "removed_missing"))
                events["removed"] += 1
        conn.execute("INSERT INTO universe_snapshot_log (day,n_active,n_inactive,baseline) VALUES (?,?,?,?)",
                     (day, len(act), len(ina), baseline))
    return {"status": "baseline recorded" if baseline else "ok", "day": day, "active": len(act), "inactive_listed": len(ina), "events": events}


def report() -> dict:
    with get_db() as conn:
        _ensure(conn)
        snaps = conn.execute("SELECT COUNT(*) c, MIN(day) a, MAX(day) b FROM universe_snapshot_log").fetchone()
        gone = [dict(r) for r in conn.execute("SELECT symbol, inactive_since, status FROM universe_members WHERE status!='active' ORDER BY inactive_since DESC LIMIT 25")]
        n_gone = conn.execute("SELECT COUNT(*) c FROM universe_members WHERE status!='active'").fetchone()["c"]
        n_act = conn.execute("SELECT COUNT(*) c FROM universe_members WHERE status='active'").fetchone()["c"]
        try:
            tracked = {r["symbol"] for r in conn.execute("SELECT DISTINCT symbol FROM market_daily_bars")}
        except Exception:
            tracked = set()
        act_syms = {r["symbol"] for r in conn.execute("SELECT symbol FROM universe_members WHERE status='active'")}
        gone_syms = {r["symbol"] for r in conn.execute("SELECT symbol FROM universe_members WHERE status!='active'")}
    if not snaps["c"]:
        return {"status": "no snapshots yet", "hint": "POST /trade/universe/snapshot, then it records daily"}
    cover = len(tracked & act_syms) / n_act * 100 if n_act else 0
    return {
        "status": "ok", "snapshots": snaps["c"], "first_day": snaps["a"], "last_day": snaps["b"],
        "active_now": n_act, "left_since_recording_began": n_gone, "recent_departures": gone,
        "tracked_symbols_that_left": sorted(tracked & gone_syms),
        "price_history_covers_pct_of_listed": round(cover, 1),
        "plain": (f"Recording since {snaps['a']}: {n_gone} stock(s) have left the listed market since then. "
                  f"Predicta keeps prices for {round(cover, 1)}% of today's listed US stocks. "
                  + ("Too early to redo any test survivor-free." if snaps["c"] < 120 else "Enough days to start survivor-free tests.")),
        "limit": "Forward-only. Stocks that vanished BEFORE the first snapshot are not recoverable here.",
    }
