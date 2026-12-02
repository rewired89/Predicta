import os, sys, tempfile
os.environ["PREDICTA_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from db.database import get_db, init_db
init_db()
from fetchers import position_guard as pg
from models.trading.shared import exec_cost as ec

with get_db() as c:
    cols = [r["name"] for r in c.execute("PRAGMA table_info(intraday_trades)")]
    need = {"engine": "low_value", "symbol": "AAA", "side": "long", "entry_price": 10.0, "qty": 10, "is_hypothetical": 0,
            "alpaca_order_id": "o1", "entry_time": "2026-12-02T14:00:00", "logged_at": "2026-12-02T14:00:00"}
    use = {k: v for k, v in need.items() if k in cols}
    c.execute(f"INSERT INTO intraday_trades ({','.join(use)}) VALUES ({','.join('?'*len(use))})", list(use.values()))
pg._alp.get_order = lambda oid: {"status": "filled", "filled_avg_price": "10.05", "filled_qty": "10"}
assert pg.reconcile_entry_fills("low_value") == 1
assert pg.reconcile_entry_fills("low_value") == 0          # idempotent
with get_db() as c:
    assert abs(c.execute("SELECT entry_price p FROM intraday_trades").fetchone()["p"] - 10.05) < 1e-9
    s = c.execute("SELECT signal_price, fill_price, cost_bps FROM fill_slippage").fetchall()
assert len(s) == 1 and abs(s[0]["cost_bps"] - 50) < 1e-6 and s[0]["signal_price"] == 10.0
print("fill reconcile + slippage OK")

# closed trade that was never reconciled while open: still measured, with timestamps kept separately
with get_db() as c:
    use2 = dict(use); use2.update({"symbol": "BBB", "entry_price": 20.0, "alpaca_order_id": "o2", "exit_time": "2026-12-03T15:00:00", "exit_price": 21.0})
    c.execute(f"INSERT INTO intraday_trades ({','.join(use2)}) VALUES ({','.join('?'*len(use2))})", list(use2.values()))
pg._alp.get_order = lambda oid: {"status": "filled", "filled_avg_price": "20.10", "filled_qty": "10",
                                 "submitted_at": "2026-12-02T14:01:00Z", "filled_at": "2026-12-02T14:01:03Z"}
pg.reconcile_entry_fills("low_value")
with get_db() as c:
    row = c.execute("SELECT * FROM fill_slippage WHERE symbol='BBB'").fetchone()
assert row and abs(row["cost_bps"] - 50) < 1e-6 and row["source"] == "closed_or_late"
assert row["submitted_at"] == "2026-12-02T14:01:00Z" and row["filled_at"] == "2026-12-02T14:01:03Z" and row["decision_time"]
print("closed-trade slippage OK")
