import os, sys, tempfile
os.environ["PREDICTA_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from db.database import init_db
try: init_db()
except Exception: pass
from fetchers import crypto_data as cd
from models.crypto import backtest as bt, simulator as sim

# 1. parsers and storage
al = {"bars": {"BTC/USD": [{"t": "2026-01-01T00:00:00Z", "o": 1, "h": 3, "l": .5, "c": 2, "v": 9}, {"t": "bad"}]}}
assert cd.parse_alpaca(al, "BTC/USD") == [("2026-01-01T00:00:00Z", 1.0, 3.0, 0.5, 2.0, 9.0)]
cb = [[1767225600, 0.5, 3, 1, 2, 9], [1767139200, 0.4, 2, 1, 1.5, 7]]            # newest first, [t, low, high, open, close, vol]
p = cd.parse_coinbase(cb)
assert p[0][0] < p[1][0] and p[1][1:] == (1.0, 3.0, 0.5, 2.0, 9.0)
assert cd.store("BTC", "1D", p, "coinbase") == 2 and cd.store("BTC", "1D", p, "alpaca") == 0   # first writer wins

# 2. drawdown by hand: peak 2 -> trough 1 = -50%
assert abs(bt.max_drawdown(np.array([1, 2, 1, 1.5])) + 0.5) < 1e-12

# 3. engine by hand: close=[100,110,121], enter day 1 at exec 105, cost 1%: eq=(1-0.01)*(110/105) then day2 +10%
close = np.array([100., 110., 121.]); ex = np.array([100., 105., 110.]); tgt = np.array([0., 1., 1.])
r = bt.simulate(close, ex, tgt, 1, 2, 0.01)
want = (1 - 0.01) * (110 / 105) * (121 / 110)
assert abs(r["equity"][-1] - want) < 1e-12 and r["trades"] == 1

# 4. no look-ahead: target[d] uses only closes up to d-1; trade happens a day AFTER the signal
c = np.array([10, 10, 10, 12, 12, 12, 12, 12.], float)
t = bt.build_targets(c, "plain", sma_days=3)
assert t[3] == 0 and t[4] == 1                    # signal first true at index 3 (12 > mean(10,10,12)); position starts day 4
c2 = c.copy(); c2[6:] = [1, 1]                    # change the future: earlier targets must not move
assert np.array_equal(bt.build_targets(c2, "plain", sma_days=3)[:6], t[:6])

# 5. after-tax by hand: gain 0.5 short-term 32% -> 1.5 - 0.16 = 1.34; held >=365 days uses 15%
at = bt.after_tax(np.array([1.0, 1.5]), np.array([1, 0]), [(0, "in", 1.0), (1, "out", 1.5)])
assert abs(at - 1.34) < 1e-12
eq = np.r_[1.0, np.ones(398), 1.5]; w = np.r_[np.ones(399), 0]
at2 = bt.after_tax(eq, w, [(0, "in", 1.0), (399, "out", 1.5)])
assert abs(at2 - (1.5 - 0.15 * 0.5)) < 1e-12

# 6. end to end on synthetic data: up, crash, recover with wiggles. Trend rule should cut the drawdown; holdout opens once.
rng = np.random.default_rng(3)
drift = np.r_[np.full(700, 0.002), np.full(200, -0.008), np.full(400, 0.0025), np.zeros(300)]
rets = drift + rng.normal(0, 0.03, len(drift))
px = 100 * np.exp(np.cumsum(rets))
ts = pd.date_range("2020-01-01", periods=len(px), freq="D", tz="UTC")
daily = pd.DataFrame({"ts": ts, "open": np.r_[px[0], px[:-1]], "high": px * 1.01, "low": px * .99, "close": px, "volume": 1.0})
res = bt.run_trend_test(daily, None, "BTC", register=False)
assert res["status"] == "ok", res
r20 = res["results"]["20bps"]
assert abs(r20["strategy"]["max_drawdown_pct"]) < abs(r20["buy_and_hold"]["max_drawdown_pct"]) + 1e-9, r20
h1 = bt.run_trend_test(daily, None, "BTC", holdout=True, register=False)
assert h1["status"] == "ok" and "HOLDOUT" in h1["period"]
h2 = bt.run_trend_test(daily, None, "BTC", holdout=True, register=False)
assert h2["status"] == "holdout already opened"
assert bt.run_trend_test(daily.iloc[:300], None, "BTC", register=False)["status"] == "not enough history"
vs = bt.run_trend_test(daily, None, "ETH", variant="vol_scaled", register=False)
assert vs["status"] == "ok" and vs["results"]["20bps"]["strategy"]["time_invested_pct"] > 0

# 7. calculators by hand
flat = np.full(400, 100.0)
d = sim.dca_vs_lump(flat, 100, 6, fee_bps=0)
assert d["median_final_dca"] == 600 and d["median_final_lump"] == 600 and d["dca_beats_lump_pct"] == 0
up = 100 * 1.01 ** np.arange(400)
assert sim.dca_vs_lump(up, 100, 6, fee_bps=0)["dca_beats_lump_pct"] == 0           # steady rise: buying early always wins
tsx = pd.Series(pd.date_range("2024-01-01", periods=6, freq="D"))
dd = sim.drawdowns(tsx, np.array([1, 2, 1, 1.5, 2.5, 2.0]))
assert dd[0]["fall_pct"] == -50.0 and dd[0]["days_to_recover"] == 2 and dd[1]["fall_pct"] == -20.0
print("crypto tests OK")
