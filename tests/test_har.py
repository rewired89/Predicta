import os, sys, tempfile
os.environ["PREDICTA_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from db.database import init_db
try: init_db()
except Exception: pass
from models.trading.horizon.har import run_har_test

def world(persistent, n_days=1000, n=40, seed=3):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2021-01-01", periods=n_days)
    # market-wide slow vol factor + stock idiosyncratic level
    if persistent:
        z = np.zeros(n_days)
        for t in range(1, n_days): z[t] = 0.985 * z[t-1] + rng.normal(0, 0.12)
        sig_mkt = 0.012 * np.exp(z)
    else:
        sig_mkt = np.full(n_days, 0.012)
    lvl = np.exp(rng.normal(0, 0.3, n))
    rows = []
    for j in range(n):
        sig = sig_mkt * lvl[j]
        r = rng.normal(0, 1, n_days) * sig
        c = 50 * np.exp(np.cumsum(r)); o = np.r_[c[0], c[:-1]]
        rng_ = np.abs(rng.normal(0, 1, n_days)) * sig * 1.6
        h = np.maximum(o, c) * (1 + rng_ * 0.5); l = np.minimum(o, c) * (1 - rng_ * 0.5)
        for i, d in enumerate(dates):
            rows.append((f"S{j}", d.date().isoformat(), o[i], h[i], l[i], c[i]))
    for i, d in enumerate(dates):
        rows.append(("SPY", d.date().isoformat(), 100, 101, 99, 100 + i * .05))
    return pd.DataFrame(rows, columns=["symbol", "bar_date", "open", "high", "low", "close"])

r1 = run_har_test(world(True), register=False)
assert r1["status"] == "ok", r1
print("persistent:", r1["plain"])
assert r1["models"]["HAR"]["verdict"] in ("BETTER", "SAME (can't tell apart)")
r0 = run_har_test(world(False), register=False)
assert r0["status"] == "ok", r0
print("constant  :", r0["plain"])
# In a constant-vol world HAR still wins a little: it shrinks the noisy 20-day average toward the pooled mean.
# So the real checks are: the win is much bigger when vol really persists, and no feature uses future bars.
assert r1["models"]["HAR"]["better_than_last20_pct"] > r0["models"]["HAR"]["better_than_last20_pct"] + 5
from models.trading.horizon.har import build
b = world(True)
a1 = build(b, 5)
b2 = b.copy(); cut = sorted(b["bar_date"].unique())[600]
b2.loc[b2["bar_date"] > cut, ["close", "high", "low"]] *= 1.5
a2 = build(b2, 5)
early = a1.index.get_level_values(0) <= sorted(b["bar_date"].unique())[590]
for c in ("d", "w", "m", "base", "ewma"):
    assert np.allclose(a1.loc[early, c].values, a2.reindex(a1.index).loc[early, c].values, equal_nan=True), c
assert 0.6 < r1["interval_80"]["actual_coverage"] < 0.95
assert run_har_test(pd.DataFrame())["status"] == "no data"
print("har tests OK")
