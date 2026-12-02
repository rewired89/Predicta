import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from scipy.stats import norm
from models.trading.horizon.multitest import reality_check, deflated_sharpe
from models.trading.horizon import factors as F

# Reality Check: pure noise across 10 rules is rarely significant; one real rule among noise is found
fp = 0
for seed in range(30):
    X = np.random.default_rng(seed).normal(0, 1, (60, 10))
    fp += reality_check(X, n_boot=1000)["p_value"] < 0.05
assert fp <= 5, fp                                   # about 5% expected, allow slack
rng = np.random.default_rng(1); X = rng.normal(0, 1, (80, 10)); X[:, 3] += 0.8
rc = reality_check(X, n_boot=2000)
assert rc["p_value"] < 0.05 and rc["best_rule_index"] == 3

# Deflated Sharpe by hand: one trial, normal returns -> Phi(SR*sqrt(n-1))
r = np.random.default_rng(2).normal(0.2, 1, 400); z = (r - r.mean()) / r.std(ddof=1)
d1 = deflated_sharpe(r, 1)
sr = r.mean() / r.std(ddof=1)
skew, kurt = (z**3).mean(), (z**4).mean()
want = norm.cdf(sr * np.sqrt(399) / np.sqrt(1 - skew * sr + (kurt - 1) / 4 * sr**2))
assert abs(d1["deflated_sharpe_prob"] - round(float(want), 4)) < 1e-3
assert deflated_sharpe(r, 50)["deflated_sharpe_prob"] < d1["deflated_sharpe_prob"]   # more tries = more skeptical

# Execution lag: entry is the day AFTER the rank day, exit is exactly h trading days after entry
rg = np.random.default_rng(5); dates = pd.bdate_range("2021-01-01", periods=900)
rows = []
for j in range(30):
    c = 50 * np.exp(np.cumsum(rg.normal(0, .015, len(dates))))
    rows += [(f"S{j}", d.date().isoformat(), v) for d, v in zip(dates, c)]
rows += [("SPY", d.date().isoformat(), 100 + i * .05) for i, d in enumerate(dates)]
sp = F.factor_period_spreads(pd.DataFrame(rows, columns=["symbol", "bar_date", "close"]), 20)
v = sp["mom_12_1"]; ds = [d.date().isoformat() for d in dates]
assert F.EXEC_LAG == 1
for a, b in zip(v["start"][:5], v["end"][:5]):
    assert ds.index(b) - ds.index(a) == 20
assert ds.index(v["start"][0]) == 260 + F.EXEC_LAG   # first rank day is index 260, entry one day later
print("multitest + lag tests OK")
