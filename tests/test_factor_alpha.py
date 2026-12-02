import os, sys, tempfile
os.environ["PREDICTA_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from db.database import init_db
try: init_db()
except Exception: pass
from fetchers import french_data as fd
from models.trading.horizon.factor_alpha import ols_nw, compound_over, run_alpha_test

# 1. parser on the real file layout (preamble, header, rows, -99.99 missing, trailing text)
txt = "This file was created...\n\n,Mkt-RF,SMB,HML,RMW,CMA,RF\n20200102,  0.86, -0.20, 0.10, 0.05, -0.01, 0.006\n20200103, -0.67, 0.30, -99.99, 0.02, 0.01, 0.006\n\nCopyright 2020 Kenneth French\n20200106,1,1,1,1,1,1\n"
p = fd.parse_csv(txt, ["mkt_rf", "smb", "hml", "rmw", "cma", "rf"])
assert list(p) == ["2020-01-02", "2020-01-03"] and p["2020-01-03"]["hml"] is None and p["2020-01-02"]["mkt_rf"] == 0.86

# 2. OLS recovers known coefficients; Newey-West SE is larger than naive when errors are autocorrelated
rng = np.random.default_rng(0); n = 4000
x = rng.normal(size=n); e = np.zeros(n)
for t in range(1, n): e[t] = 0.7 * e[t-1] + rng.normal()
y = 0.5 + 2 * x + e
X = np.column_stack([np.ones(n), x])
b, se_nw, t = ols_nw(y, X, lags=10)
assert abs(b[0] - 0.5) < 0.15 and abs(b[1] - 2) < 0.1
_, se0, _ = ols_nw(y, X, lags=0)
assert se_nw[0] > se0[0] * 1.5

# 3. compounding by hand: +1%,+2%,+3% over (d0, d3] -> 1.01*1.02-1
ff = pd.DataFrame({"d": ["2020-01-01", "2020-01-02", "2020-01-03", "2020-01-04"],
                   "mkt_rf": [9, 1.0, 2.0, 3.0]})
c = compound_over(ff, ["mkt_rf"], ["2020-01-01"], ["2020-01-04"])
assert abs(c[0, 0] - (1.01 * 1.02 * 1.03 - 1)) < 1e-12

# 4. end to end on random stocks + random factors: no alpha should clear the bar
dates = pd.bdate_range("2021-01-01", periods=1000)
rows = []
for j in range(50):
    c_ = 50 * np.exp(np.cumsum(rng.normal(0, 0.015, len(dates))))
    rows += [(f"S{j}", d.date().isoformat(), v) for d, v in zip(dates, c_)]
rows += [("SPY", d.date().isoformat(), 100 + i * .05) for i, d in enumerate(dates)]
bars = pd.DataFrame(rows, columns=["symbol", "bar_date", "close"])
ffd = pd.DataFrame({"d": [d.date().isoformat() for d in dates]})
for k in ["mkt_rf", "smb", "hml", "rmw", "cma", "rf", "mom"]:
    ffd[k] = rng.normal(0, 0.8, len(dates))
r = run_alpha_test(bars, ffd, horizon=20, register=False)
assert r["status"] == "ok", r
print({k: v.get("alpha_t_stat") for k, v in r["rules"].items()})
# false-positive rate over several random worlds at the 95% bar: should be near 5% per rule, not 40%
fp = tot = 0
for seed in range(1, 9):
    g = np.random.default_rng(seed); rows = []
    for j in range(40):
        c_ = 50 * np.exp(np.cumsum(g.normal(0, 0.015, len(dates))))
        rows += [(f"S{j}", d.date().isoformat(), v) for d, v in zip(dates, c_)]
    rows += [("SPY", d.date().isoformat(), 100 + i * .05) for i, d in enumerate(dates)]
    f2 = ffd.copy()
    for k in ["mkt_rf", "smb", "hml", "rmw", "cma", "rf", "mom"]: f2[k] = g.normal(0, 0.8, len(dates))
    rr_ = run_alpha_test(pd.DataFrame(rows, columns=["symbol", "bar_date", "close"]), f2, horizon=20, register=False)
    for v in rr_["rules"].values():
        tot += 1; fp += v.get("verdict") == "ALPHA (clears the bar)"
print("false positives", fp, "of", tot)
assert fp / tot < 0.15
assert run_alpha_test(bars, pd.DataFrame())["status"] == "no factor data"
print("factor alpha tests OK;", r["plain"])
