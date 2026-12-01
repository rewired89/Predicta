import os, sys, tempfile
os.environ["PREDICTA_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from db.database import get_db, init_db
try:
    init_db()
except Exception:
    pass
from models.trading.shared import research_registry as rr, vol_tracking as vt

# Sidak by hand: n=1 -> 0.05; n=10 -> 1-(0.95)^(0.1)
assert abs(rr.sidak_alpha(1) - 0.05) < 1e-12
assert abs(rr.sidak_alpha(10) - (1 - 0.95 ** 0.1)) < 1e-12
rep = rr.registry_report()
assert rep["tests_counted"] == len(rr.PRIOR_TESTS) and rep["needed_confidence_pct"] > 99

t = rr.register_test("x", "h", "m", "p>0")
assert rr.registry_report()["tests_counted"] == len(rr.PRIOR_TESTS) + 1
rr.record_result(t["id"], "no edge", False)

vt.log_forecast("AAA", "2026-11-30", 5, 0.02, 0.021, 10.0)
vt.log_forecast("BBB", "2026-11-30", 5, 0.03, 0.025, 20.0)
day = rr.datetime.now(rr.timezone.utc).date().isoformat()
f = rr.freeze_forecasts(day)
assert f["status"] == "frozen" and f["n_rows"] == 2, f
assert rr.freeze_forecasts(day)["status"] == "already frozen"
assert rr.verify_chain()["ok"]
with get_db() as c:
    c.execute("UPDATE vol_forecast_log SET forecast_vol=0.5 WHERE symbol='AAA'")
assert not rr.verify_chain()["ok"]   # editing a past forecast breaks the chain
print("registry tests OK")
