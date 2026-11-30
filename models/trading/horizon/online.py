"""
Online-learning test (research only, changes no engine).

Question: does Predicta get better if it re-learns more often, or lets recent days count more,
instead of "learn once a month, treat every past day the same"?

Each variant runs the same honest walk-forward test (never sees the future, h-day gap before
each test block). All variants are scored on exactly the same test days, and compared with the
current method month by month, with a 95% bootstrap range, so luck can't pass as improvement.
Targets: "vol" = how much a stock will swing (error = average miss of the forecast daily swing),
"direction" = beats-the-market probability (error = Brier score). Lower error is better.
"""
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from models.trading.horizon.features import apply_clip, build_panel, feature_cols, fit_clip, load_bars

MIN_TRAIN_ROWS = 3000
BASE = "current: learn monthly, all days count the same"
VARIANTS = {
    BASE: dict(step=21, halflife=None, window=None),
    "learn weekly, all days count the same": dict(step=5, halflife=None, window=None),
    "learn monthly, recent days count more (6-month half-life)": dict(step=21, halflife=126, window=None),
    "learn weekly, recent days count more (6-month half-life)": dict(step=5, halflife=126, window=None),
    "learn monthly, only the last 2 years": dict(step=21, halflife=None, window=504),
}


def _model(kind):
    if kind == "vol":
        return make_pipeline(StandardScaler(), Ridge(alpha=10.0)), "ridge__sample_weight"
    return make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=300)), "logisticregression__sample_weight"


def walk(panel: pd.DataFrame, cols, horizon: int, kind: str, step: int, halflife, window) -> pd.Series:
    """Average error per test day for one variant."""
    tgt = "fwd_vol" if kind == "vol" else "label"
    data = panel.dropna(subset=[tgt])
    if kind == "vol":
        data = data[data["fwd_vol"] > 0]
    dates = sorted(data.index.get_level_values(0).unique())
    pos = pd.Series(np.arange(len(dates)), index=dates)
    rd = pos.reindex(data.index.get_level_values(0)).to_numpy()
    out = []
    first = 0
    while first < len(dates):                       # find the first block that has enough training rows
        if (rd < first - horizon).sum() >= MIN_TRAIN_ROWS:
            break
        first += 1
    while first < len(dates):
        tr = rd < first - horizon                     # the gap: training labels must be fully in the past
        if window:
            tr &= rd >= first - horizon - window
        te = (rd >= first) & (rd < first + step)
        train, test = data[tr], data[te]
        if len(train) >= MIN_TRAIN_ROWS and not test.empty and (kind == "vol" or train["label"].nunique() > 1):
            bounds = fit_clip(train, cols)
            trc, tec = apply_clip(train, cols, bounds), apply_clip(test, cols, bounds)
            w = None
            if halflife:
                age = (first - horizon - 1) - rd[tr]
                w = 0.5 ** (age / halflife)
            mdl, wname = _model(kind)
            y = np.log(train["fwd_vol"].to_numpy()) if kind == "vol" else train["label"].to_numpy()
            mdl.fit(trc[cols].to_numpy(), y, **({wname: w} if w is not None else {}))
            if kind == "vol":
                err = np.abs(np.exp(mdl.predict(tec[cols].to_numpy())) - test["fwd_vol"].to_numpy())
            else:
                err = (mdl.predict_proba(tec[cols].to_numpy())[:, 1] - test["label"].to_numpy()) ** 2
            out.append(pd.Series(err, index=test.index.get_level_values(0)).groupby(level=0).mean())
        first += step
    return pd.concat(out) if out else pd.Series(dtype=float)


def _boot(xs, n=2000, seed=1):
    rnd = np.random.default_rng(seed)
    xs = np.asarray(xs)
    m = np.sort([rnd.choice(xs, len(xs)).mean() for _ in range(n)])
    return float(m[int(0.025 * n)]), float(m[int(0.975 * n)])


def run_online_test(horizon: int = 5, kind: str = "vol", bars=None, panel=None) -> dict:
    bars = load_bars() if bars is None else bars
    panel = build_panel(bars, horizon) if panel is None else panel
    if panel.empty:
        return {"status": "insufficient_data"}
    cols = feature_cols(panel)
    runs = {name: walk(panel, cols, horizon, kind, **cfg) for name, cfg in VARIANTS.items()}
    if any(r.empty for r in runs.values()):
        return {"status": "insufficient_data", "detail": "not enough history for every variant yet (needs about 2.5+ years)"}
    common = sorted(set.intersection(*[set(r.index) for r in runs.values()]))
    if len(common) < 60:
        return {"status": "insufficient_data", "detail": f"only {len(common)} shared test days"}
    err = {k: v.loc[common] for k, v in runs.items()}
    months = pd.Series([d[:7] for d in common], index=common)
    base_m = err[BASE].groupby(months).mean()
    out = {"status": "ok", "target": kind, "horizon_days": horizon, "test_days": len(common),
           "months": int(base_m.size), "variants": {}}
    if kind == "vol":
        naive = panel.reindex(panel.index[panel.index.get_level_values(0).isin(common)])
        naive = naive.dropna(subset=["fwd_vol", "vol_20"])
        out["same_as_last_20_days_error"] = round(float((naive["vol_20"] - naive["fwd_vol"]).abs().mean()), 6)
    for name in VARIANTS:
        e = err[name]
        row = {"average_error": round(float(e.mean()), 6)}
        if name != BASE:
            d = (base_m - e.groupby(months).mean()).to_numpy()          # positive = better than current
            lo, hi = _boot(d)
            row["better_than_current_pct"] = round(float((1 - e.mean() / err[BASE].mean()) * 100), 2)
            row["gain_95ci"] = [round(lo, 6), round(hi, 6)]
            row["verdict"] = "BETTER" if lo > 0 else ("WORSE" if hi < 0 else "SAME (can't tell apart)")
        out["variants"][name] = row
    best = [k for k, v in out["variants"].items() if v.get("verdict") == "BETTER"]
    out["plain"] = ((f"Tested {len(common)} days over {out['months']} months, never peeking at the future. "
                     + ("These beat the current method: " + "; ".join(best) + ". Worth adopting after a forward check."
                        if best else "None of the faster or recent-focused versions clearly beat the current monthly method, so there is no reason to change it.")))
    return out
