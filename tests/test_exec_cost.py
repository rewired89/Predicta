import os, sys, tempfile
os.environ["PREDICTA_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from datetime import datetime, timezone
from db.database import get_db, init_db
try: init_db()
except Exception: pass
from models.trading.shared import exec_cost as ec

# hours gate: Tue 2026-12-01 15:00 UTC = 10:00 ET (open to record); 13:00 UTC = 08:00 ET (closed); Sunday closed
assert ec.in_regular_hours(datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc))
assert not ec.in_regular_hours(datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc))
assert not ec.in_regular_hours(datetime(2026, 11, 29, 16, 0, tzinfo=timezone.utc))

def fake(symbols):
    out = {}
    for i, s in enumerate(symbols):
        px = [1.0, 3.0, 7.0, 15.0, 40.0][i % 5]
        sp = [0.04, 0.03, 0.02, 0.01, 0.02][i % 5]   # dollars -> bps: 400, 100, 29, 7, 5
        out[s] = {"latestQuote": {"bp": px - sp / 2, "ap": px + sp / 2, "t": "x"}}
    out["BAD"] = {"latestQuote": {"bp": 5.0, "ap": 4.9}}      # crossed, must be dropped
    out["NONE"] = {}
    return out
ec._fetch_snapshots = fake
syms = [f"S{i}" for i in range(100)]
assert ec.record_spreads(syms, now_utc=datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc))["status"].startswith("skipped")
r = ec.record_spreads(syms + ["BAD", "NONE"], force=True)
assert r["stored"] == 100, r
rep = ec.report()
b = {x["price"]: x for x in rep["buckets"]}
assert abs(b["under $2"]["median_round_trip_bps"] - 400) < 1, b
assert b["under $2"]["verdict"] == "assumption too LOW" and b["over $20"]["verdict"] == "assumption OK"
assert "under $2" in rep["plain"]
print("exec cost tests OK")
