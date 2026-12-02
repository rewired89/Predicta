import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from models.trading.horizon.delist_adjust import apply_delisting_losses
from models.trading.horizon.factors import run_factor_test

rng = np.random.default_rng(5)
dates = pd.bdate_range("2021-01-01", periods=1000)
rows = []
for j in range(50):
    n = 700 if j < 10 else 1000          # first 10 stocks stop trading (delisted) at day 700
    c = 50 * np.exp(np.cumsum(rng.normal(0, 0.015, n)))
    rows += [(f"S{j}", d.date().isoformat(), v, v, v, v, 1e6) for d, v in zip(dates[:n], c)]
rows += [("SPY", d.date().isoformat(), 100, 100, 100, 100 + i * .05, 1e6) for i, d in enumerate(dates)]
bars = pd.DataFrame(rows, columns=["symbol", "bar_date", "open", "high", "low", "close", "volume"])
inactive = {f"S{j}": None for j in range(10)}

adj = apply_delisting_losses(bars, 0.30, inactive)
assert len(adj) == len(bars) + 10
s0 = adj[adj.symbol == "S0"].sort_values("bar_date")
assert abs(s0.iloc[-1]["close"] / s0.iloc[-2]["close"] - 0.70) < 1e-9
assert pd.Timestamp(s0.iloc[-1]["bar_date"]).weekday() < 5
assert len(apply_delisting_losses(bars, 0.0, inactive)) == len(bars)      # off = unchanged
assert len(adj[adj.symbol == "S20"]) == 1000                               # survivors untouched
# the crash now exists in the data: holding an inactive stock over its final period shows ~-30%
close = adj.pivot_table(index="bar_date", columns="symbol", values="close").sort_index()
assert abs(close["S0"].dropna().iloc[-1] / close["S0"].dropna().iloc[-2] - 0.70) < 1e-9
assert run_factor_test(adj, 20)["status"] == "ok"
print("delist adjust tests OK")
