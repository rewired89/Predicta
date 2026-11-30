import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
import models.trading.horizon.online as O
from models.trading.horizon.features import build_panel

def make_bars(regime_change: bool, seed=3, n=1000, nsym=50):
    rnd = np.random.default_rng(seed)
    dates = [str(x.date()) for x in pd.bdate_range("2020-01-06", periods=n)]
    mkt = np.exp(0.2 * np.cumsum(rnd.normal(0, .05, n)) * 0)  # unused, keep SPY simple
    rows = []
    for sym in ["SPY"] + [f"S{i}" for i in range(nsym)]:
        base = 0.008 if sym == "SPY" else rnd.uniform(0.01, 0.025)
        z = np.zeros(n)
        for t in range(1, n):
            phi = 0.97 if (not regime_change or t < n // 2) else 0.05      # volatility stops being persistent in the 2nd half
            z[t] = phi * z[t - 1] + rnd.normal(0, 0.25)
        sig = base * np.exp(z)
        c = 30 * np.exp(np.cumsum(rnd.normal(0, 1, n) * sig))
        rows += [(sym, d, p, p * 1.004, p * 0.996, p, 1e6) for d, p in zip(dates, c)]
    return pd.DataFrame(rows, columns=["symbol", "bar_date", "open", "high", "low", "close", "volume"])

t0 = time.time()
stat = make_bars(False); regime = make_bars(True)
ps, pr = build_panel(stat, 5), build_panel(regime, 5)
a = O.run_online_test(5, "vol", bars=stat, panel=ps); print("stationary:", a["plain"]); 
b = O.run_online_test(5, "vol", bars=regime, panel=pr); print("regime change:", b["plain"])
for tag, r in (("stationary", a), ("regime", b)):
    for k, v in r["variants"].items():
        print(f"  {tag:10s} {k[:58]:58s} {str(v.get('better_than_current_pct')):>6} {v.get('verdict','')}")
assert a["status"] == b["status"] == "ok" and b["test_days"] >= 100
# stationary world: faster learning must not be called a clear win by a wide margin
assert max(v.get("better_than_current_pct", 0) for v in a["variants"].values()) < 3
# regime-change world: recency-weighted learning should do better than the current method
# (and none may be called BETTER in the stationary world, while at least one is in the regime-change world)
assert not any(v.get("verdict") == "BETTER" for v in a["variants"].values()), a["variants"]
rec = {k: v for k, v in b["variants"].items() if "recent days count more" in k or "last 2 years" in k}
assert any(v["verdict"] == "BETTER" for v in rec.values()), b["variants"]
for k in rec:                                   # recency helps more when the world changed than when it did not
    assert rec[k]["better_than_current_pct"] > a["variants"][k]["better_than_current_pct"], k
import json; json.dumps(b, allow_nan=False)
# direction target runs
d = O.run_online_test(5, "direction", bars=stat, panel=ps); assert d["status"] == "ok"
print("direction ok", round(time.time() - t0), "s")
print("online tests OK")
