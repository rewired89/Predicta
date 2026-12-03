"""
Crypto price data (2026-12-03). Read-only, no orders. BTC and ETH only (Version 1).

Two free sources:
 - Alpaca crypto bars (same keys as stocks): daily and hourly, recorded going forward.
 - Coinbase Exchange public candles (no key): long history for backfill (daily and hourly).
Both land in `crypto_bars` (symbol like 'BTC', timeframe '1D' or '1H', ts = bar START in UTC). A row from Coinbase never
overwrites an Alpaca row for the same bar (first writer wins); prices from two venues differ slightly, so the source is kept.
"""
import logging
import time
from datetime import datetime, timedelta, timezone

import requests

from db.database import get_db

log = logging.getLogger("crypto_data")
COINS = {"BTC": {"alpaca": "BTC/USD", "coinbase": "BTC-USD"}, "ETH": {"alpaca": "ETH/USD", "coinbase": "ETH-USD"}}
_DDL = """CREATE TABLE IF NOT EXISTS crypto_bars (
    symbol TEXT NOT NULL, tf TEXT NOT NULL, ts TEXT NOT NULL, open REAL, high REAL, low REAL, close REAL, volume REAL,
    source TEXT NOT NULL, PRIMARY KEY (symbol, tf, ts))"""
COINBASE = "https://api.exchange.coinbase.com"


def _ensure(conn):
    conn.execute(_DDL)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_alpaca(payload: dict, alpaca_symbol: str) -> list:
    out = []
    for b in (payload.get("bars") or {}).get(alpaca_symbol, []) or []:
        try:
            out.append((b["t"][:19] + "Z", float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]), float(b.get("v") or 0)))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def parse_coinbase(rows: list) -> list:
    """Coinbase candle: [time(sec), low, high, open, close, volume], newest first."""
    out = []
    for r in rows or []:
        try:
            ts = datetime.fromtimestamp(int(r[0]), tz=timezone.utc)
            out.append((_iso(ts), float(r[3]), float(r[2]), float(r[1]), float(r[4]), float(r[5])))
        except (IndexError, TypeError, ValueError):
            continue
    return sorted(out)


def store(symbol: str, tf: str, rows: list, source: str) -> int:
    with get_db() as conn:
        _ensure(conn)
        n = 0
        for ts, o, h, l, c, v in rows:
            cur = conn.execute("INSERT OR IGNORE INTO crypto_bars (symbol,tf,ts,open,high,low,close,volume,source) VALUES (?,?,?,?,?,?,?,?,?)",
                               (symbol, tf, ts, o, h, l, c, v, source))
            n += cur.rowcount
    return n


def fetch_alpaca(coin: str, tf: str, start: datetime) -> list:
    from fetchers.alpaca import DATA_BASE_URL, _headers
    sym = COINS[coin]["alpaca"]
    rows, token = [], None
    for _ in range(40):
        params = {"symbols": sym, "timeframe": "1Day" if tf == "1D" else "1Hour", "start": _iso(start), "limit": 10000, "sort": "asc"}
        if token:
            params["page_token"] = token
        r = requests.get(f"{DATA_BASE_URL}/v1beta3/crypto/us/bars", headers=_headers(), params=params, timeout=30)
        r.raise_for_status()
        j = r.json()
        rows += parse_alpaca(j, sym)
        token = j.get("next_page_token")
        if not token:
            break
    return rows


def fetch_coinbase(coin: str, tf: str, start: datetime, end: datetime, pause: float = 0.15) -> list:
    gran = 86400 if tf == "1D" else 3600
    span = timedelta(seconds=gran * 300)
    rows, cur = [], start
    while cur < end:
        nxt = min(cur + span, end)
        r = requests.get(f"{COINBASE}/products/{COINS[coin]['coinbase']}/candles",
                         params={"granularity": gran, "start": _iso(cur), "end": _iso(nxt)}, timeout=30,
                         headers={"User-Agent": "research-script"})
        r.raise_for_status()
        rows += parse_coinbase(r.json())
        cur = nxt
        time.sleep(pause)
    return rows


def record_recent(days: int = 10) -> dict:
    """Daily job: last few days of daily + hourly bars from Alpaca. Safe to repeat."""
    res = {}
    start = datetime.now(timezone.utc) - timedelta(days=days)
    for coin in COINS:
        for tf in ("1D", "1H"):
            try:
                res[f"{coin}_{tf}"] = store(coin, tf, fetch_alpaca(coin, tf, start), "alpaca")
            except Exception as e:
                res[f"{coin}_{tf}"] = f"error: {type(e).__name__}"
    return res


def backfill(years_daily: int = 10, years_hourly: int = 10) -> dict:
    """One-off: long history from Coinbase (daily and hourly), then Alpaca on top for its own recent range."""
    end = datetime.now(timezone.utc)
    res = {}
    for coin in COINS:
        for tf, yrs in (("1D", years_daily), ("1H", years_hourly)):
            start = end - timedelta(days=365 * yrs)
            try:
                res[f"{coin}_{tf}_coinbase"] = store(coin, tf, fetch_coinbase(coin, tf, start, end), "coinbase")
            except Exception as e:
                res[f"{coin}_{tf}_coinbase"] = f"error: {type(e).__name__}: {e}"[:120]
    res["alpaca_recent"] = record_recent(days=30)
    return res


def load(coin: str, tf: str):
    import pandas as pd
    with get_db() as conn:
        _ensure(conn)
        rows = [dict(r) for r in conn.execute("SELECT ts, open, high, low, close, volume, source FROM crypto_bars WHERE symbol=? AND tf=? ORDER BY ts", (coin, tf))]
    df = pd.DataFrame(rows)
    if not df.empty:
        df["ts"] = pd.to_datetime(df["ts"], utc=True)
    return df


def status() -> dict:
    with get_db() as conn:
        _ensure(conn)
        rows = conn.execute("SELECT symbol, tf, COUNT(*) n, MIN(ts) a, MAX(ts) b FROM crypto_bars GROUP BY symbol, tf").fetchall()
    return {"series": [dict(r) for r in rows], "backfill": backfill_state()}


_BF = {"running": False, "started_at": None, "finished_at": None, "result": None}


def start_backfill_async(years_daily: int = 10, years_hourly: int = 10) -> dict:
    """Backfill runs for a minute or two, so it runs in a background thread and status() shows how it went."""
    import threading
    if _BF["running"]:
        return {"started": False, "reason": "already running", **{k: _BF[k] for k in ("started_at",)}}

    def work():
        try:
            _BF["result"] = backfill(years_daily, years_hourly)
        except Exception as e:
            _BF["result"] = {"error": f"{type(e).__name__}: {e}"[:200]}
        finally:
            _BF["running"] = False
            _BF["finished_at"] = datetime.now(timezone.utc).isoformat()

    _BF.update(running=True, started_at=datetime.now(timezone.utc).isoformat(), finished_at=None, result=None)
    threading.Thread(target=work, daemon=True).start()
    return {"started": True, "started_at": _BF["started_at"]}


def backfill_state() -> dict:
    return dict(_BF)
