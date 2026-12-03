"""
Research discipline (2026-12-01, chunk 1 of the 'deeper, not bigger' plan). Read-only, changes no engine.

1. Pre-registration: write the hypothesis, metric and pass rule down BEFORE running a test; the text is
   hashed so it cannot be quietly changed after the result is known.
2. Test counter + multiple-testing correction: every test run is counted; with n tests the bar for
   calling one 'real' gets stricter (Sidak: alpha_each = 1 - (1 - 0.05)^(1/n)).
3. Forward proof: each day's volatility forecasts are hashed into a chain (each day's hash includes the
   previous day's) so nobody can edit past forecasts after seeing outcomes. The hash goes to HSIP if configured.
"""
from __future__ import annotations
import hashlib
import json
from datetime import datetime, timezone

from db.database import get_db

FAMILY_ALPHA = 0.05
_DDL = """CREATE TABLE IF NOT EXISTS research_registry (
    id INTEGER PRIMARY KEY, registered_at TEXT NOT NULL, name TEXT NOT NULL, hypothesis TEXT NOT NULL,
    metric TEXT NOT NULL, pass_rule TEXT NOT NULL, plan_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'registered', result TEXT, passed INTEGER, resolved_at TEXT);
CREATE TABLE IF NOT EXISTS forecast_freeze (
    day TEXT PRIMARY KEY, n_rows INTEGER NOT NULL, rows_hash TEXT NOT NULL, prev_hash TEXT, chain_hash TEXT NOT NULL,
    frozen_at TEXT NOT NULL, hsip_receipt TEXT)"""

# Tests already run before the registry existed (counted, no pre-registration, so weaker evidence).
PRIOR_TESTS = [
    "Horizon backtest (stocks, direction)", "FX backtest EUR/USD", "FX backtest GBP/USD", "FX backtest USD/JPY",
    "FX carry/macro compare (3 pairs)", "Horizon volatility forecast", "Prime-number levels test",
    "Online-learning test (vol)", "Online-learning test (direction)", "Famous-factor scoreboard (5 rules)",
]


def _ensure(conn):
    for s in _DDL.split(";"):
        conn.execute(s)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def register_test(name: str, hypothesis: str, metric: str, pass_rule: str) -> dict:
    plan = json.dumps({"name": name, "hypothesis": hypothesis, "metric": metric, "pass_rule": pass_rule}, sort_keys=True)
    with get_db() as conn:
        _ensure(conn)
        cur = conn.execute("INSERT INTO research_registry (registered_at,name,hypothesis,metric,pass_rule,plan_hash) VALUES (?,?,?,?,?,?)",
                           (datetime.now(timezone.utc).isoformat(), name, hypothesis, metric, pass_rule, _sha(plan)))
        return {"id": cur.lastrowid, "plan_hash": _sha(plan)}


def record_result(test_id: int, result: str, passed: bool) -> dict:
    with get_db() as conn:
        _ensure(conn)
        conn.execute("UPDATE research_registry SET status='resolved', result=?, passed=?, resolved_at=? WHERE id=? AND status='registered'",
                     (result, int(passed), datetime.now(timezone.utc).isoformat(), test_id))
    return {"id": test_id, "recorded": True}


def sidak_alpha(n_tests: int, family_alpha: float = FAMILY_ALPHA) -> float:
    return 1 - (1 - family_alpha) ** (1.0 / max(1, n_tests))


def registry_report() -> dict:
    with get_db() as conn:
        _ensure(conn)
        rows = [dict(r) for r in conn.execute("SELECT * FROM research_registry ORDER BY id").fetchall()]
    n = len(PRIOR_TESTS) + len(rows)
    a = sidak_alpha(n)
    return {
        "tests_counted": n, "before_registry": len(PRIOR_TESTS), "registered": len(rows),
        "per_test_alpha": round(a, 5), "needed_confidence_pct": round((1 - a) * 100, 2),
        "plain": (f"{n} tests have been run on the same data. To keep the chance of a lucky false win at 5% overall, "
                  f"each new test must clear {round((1 - a) * 100, 2)}% confidence, not 95%."),
        "prior_tests": PRIOR_TESTS, "registered_tests": rows,
    }


def freeze_forecasts(day: str | None = None) -> dict:
    """Hash every forecast made on `day` (default today UTC), chained to the previous freeze. Idempotent."""
    day = day or datetime.now(timezone.utc).date().isoformat()
    with get_db() as conn:
        _ensure(conn)
        have = conn.execute("SELECT * FROM forecast_freeze WHERE day=?", (day,)).fetchone()
        if have:
            return {"status": "already frozen", **{k: have[k] for k in ("day", "n_rows", "chain_hash")}}
        try:
            rows = conn.execute("SELECT symbol, as_of, horizon, forecast_vol, trailing_vol FROM vol_forecast_log "
                                "WHERE substr(made_at,1,10)=? ORDER BY symbol, as_of, horizon", (day,)).fetchall()
        except Exception:
            rows = []
        if not rows:
            return {"status": "no forecasts made that day"}
        body = json.dumps([[r["symbol"], r["as_of"], r["horizon"], round(r["forecast_vol"], 8),
                            None if r["trailing_vol"] is None else round(r["trailing_vol"], 8)] for r in rows],
                          separators=(",", ":"))
        rows_hash = _sha(body)
        prev = conn.execute("SELECT chain_hash FROM forecast_freeze ORDER BY day DESC LIMIT 1").fetchone()
        prev_hash = prev["chain_hash"] if prev else ""
        chain = _sha(prev_hash + rows_hash + day)
        receipt = None
        try:
            from fetchers.hsip_client import attest_transaction
            r = attest_transaction("forecast_freeze", "research_vol_forecast",
                                   {"day": day, "rows_hash": rows_hash, "chain_hash": chain, "n_rows": len(rows)})
            receipt = json.dumps(r, default=str) if r else None
        except Exception:
            receipt = None
        conn.execute("INSERT INTO forecast_freeze (day,n_rows,rows_hash,prev_hash,chain_hash,frozen_at,hsip_receipt) VALUES (?,?,?,?,?,?,?)",
                     (day, len(rows), rows_hash, prev_hash, chain, datetime.now(timezone.utc).isoformat(), receipt))
        return {"status": "frozen", "day": day, "n_rows": len(rows), "chain_hash": chain, "attested_to_hsip": receipt is not None}


def verify_chain() -> dict:
    """Recompute every day's hash from the stored forecasts; any edit breaks the chain."""
    with get_db() as conn:
        _ensure(conn)
        freezes = [dict(r) for r in conn.execute("SELECT * FROM forecast_freeze ORDER BY day").fetchall()]
        prev = ""
        for f in freezes:
            rows = conn.execute("SELECT symbol, as_of, horizon, forecast_vol, trailing_vol FROM vol_forecast_log "
                                "WHERE substr(made_at,1,10)=? ORDER BY symbol, as_of, horizon", (f["day"],)).fetchall()
            body = json.dumps([[r["symbol"], r["as_of"], r["horizon"], round(r["forecast_vol"], 8),
                                None if r["trailing_vol"] is None else round(r["trailing_vol"], 8)] for r in rows], separators=(",", ":"))
            if _sha(body) != f["rows_hash"] or _sha(prev + f["rows_hash"] + f["day"]) != f["chain_hash"]:
                return {"ok": False, "broken_at": f["day"], "days_checked": freezes.index(f)}
            prev = f["chain_hash"]
    return {"ok": True, "days_checked": len(freezes)}
