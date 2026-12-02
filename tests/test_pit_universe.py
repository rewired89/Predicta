import os, sys, tempfile
os.environ["PREDICTA_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from db.database import get_db, init_db
try: init_db()
except Exception: pass
from models.trading.shared import pit_universe as pu

def mk(syms): return [{"symbol": s, "name": s, "exchange": "NASDAQ", "tradable": True, "shortable": True} for s in syms]
base = [f"S{i}" for i in range(150)]
def fetcher(active, inactive):
    return lambda st: mk(active) if st == "active" else mk(inactive)

r = pu.snapshot("2026-12-01", fetcher(base, []))
assert r["status"] == "baseline recorded" and r["active"] == 150
assert pu.snapshot("2026-12-01", fetcher(base, []))["status"] == "already recorded"
# day 2: S0 delisted (listed inactive), S1 silently missing, NEW1 appears
d2 = [s for s in base if s not in ("S0", "S1")] + ["NEW1"]
r = pu.snapshot("2026-12-02", fetcher(d2, ["S0"]))
assert r["events"] == {"added": 1, "removed": 2, "returned": 0}, r
with get_db() as c:
    st = {x["symbol"]: x["status"] for x in c.execute("SELECT symbol,status FROM universe_members WHERE symbol IN ('S0','S1','NEW1')")}
    assert st == {"S0": "inactive", "S1": "missing", "NEW1": "active"}, st
    ev = {(x["symbol"], x["event"]) for x in c.execute("SELECT symbol,event FROM universe_events")}
    assert ev == {("S0", "removed_inactive"), ("S1", "removed_missing"), ("NEW1", "added")}, ev
# day 3: S0 returns
r = pu.snapshot("2026-12-03", fetcher(d2 + ["S0"], []))
assert r["events"]["returned"] == 1
# a tiny/empty answer must NOT mark everything delisted
r = pu.snapshot("2026-12-04", fetcher(["S5"], []))
assert r["status"].startswith("refused")
with get_db() as c:
    assert c.execute("SELECT COUNT(*) n FROM universe_members WHERE status!='active'").fetchone()["n"] == 1  # only S1
rep = pu.report()
assert rep["left_since_recording_began"] == 1 and rep["snapshots"] == 3
print("pit universe tests OK")
