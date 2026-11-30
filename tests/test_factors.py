import os, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from models.trading.horizon.factors import run_factor_test


def world(n_days=900, n_stocks=60, mom=0.0, seed=1):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2021-01-01", periods=n_days)
    drift = rng.normal(0, 0.0006, n_stocks)  # persistent per-stock drift = planted momentum
    rets = rng.normal(0, 0.015, (n_days, n_stocks)) + mom * drift
    px = 50 * np.exp(np.cumsum(rets, axis=0))
    rows = []
    for j in range(n_stocks):
        for i, d in enumerate(dates):
            rows.append((f"S{j}", d.date().isoformat(), px[i, j]))
    for i, d in enumerate(dates):
        rows.append(("SPY", d.date().isoformat(), 100 + i * 0.05))
    return pd.DataFrame(rows, columns=["symbol", "bar_date", "close"])


r0 = run_factor_test(world(mom=0.0), horizon=20)
assert r0["status"] == "ok", r0
worked0 = [k for k, v in r0["factors"].items() if v["verdict"].startswith("WORKS")]
assert "mom_12_1" not in worked0, r0["factors"]["mom_12_1"]
r1 = run_factor_test(world(mom=1.0), horizon=20)
assert r1["factors"]["mom_12_1"]["verdict"].startswith("WORKS"), r1["factors"]["mom_12_1"]
assert run_factor_test(pd.DataFrame())["status"] == "no data"
print("factor tests OK", r0["plain"])
