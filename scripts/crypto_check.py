"""
One-shot crypto check (2026-12-03). Safe to run on ANY machine: it does NOT start the Predicta server, so no schedulers run and no
paper orders can be placed. It downloads BTC and ETH history from Coinbase's free public candles into this machine's own
predicta.db, then runs the pre-registered goal-B trend test on the DEVELOPMENT period only (never the holdout) and prints it.

    python scripts/crypto_check.py                 # download (about 5 minutes) then test
    python scripts/crypto_check.py --skip-download # test only, using what is already saved
"""
import argparse
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _stub_heavy_packages():
    """Predicta's package __init__ files import the whole app (httpx, scikit-learn, xgboost...). This script only needs
    requests, pandas and numpy, so load just the submodules it uses by replacing those packages with empty shells."""
    for name, rel in (("fetchers", "fetchers"), ("models", "models"), ("models.trading", os.path.join("models", "trading"))):
        if name not in sys.modules:
            m = types.ModuleType(name)
            m.__path__ = [os.path.join(ROOT, rel)]
            sys.modules[name] = m


_stub_heavy_packages()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-download", action="store_true")
    ap.add_argument("--years-daily", type=int, default=10)
    ap.add_argument("--years-hourly", type=int, default=10)
    a = ap.parse_args(argv)
    from fetchers import crypto_data as cd
    from models.crypto.backtest import run_trend_test

    if not a.skip_download:
        from datetime import datetime, timedelta, timezone
        print("Downloading history from Coinbase (daily + hourly, BTC and ETH). About 5 minutes, one line per finished piece...", flush=True)
        end = datetime.now(timezone.utc)
        bad = False
        for coin in cd.COINS:
            for tf, yrs in (("1D", a.years_daily), ("1H", a.years_hourly)):
                try:
                    rows = cd.fetch_coinbase(coin, tf, end - timedelta(days=365 * yrs), end)
                    print(f"  {coin} {tf}: {len(rows)} bars downloaded, {cd.store(coin, tf, rows, 'coinbase')} new", flush=True)
                except Exception as e:
                    bad = True
                    print(f"  {coin} {tf}: FAILED {type(e).__name__}: {e}"[:200], flush=True)
        if bad:
            print("\nSome downloads failed (see lines above). Paste this whole output back to Claude.")
    print("\nSaved data:")
    for s in cd.status()["series"]:
        print(f"  {s['symbol']} {s['tf']}: {s['n']} bars, {s['a'][:10]} to {s['b'][:10]}")

    print("\nDEVELOPMENT-period trend test (the holdout stays closed):")
    ok = True
    for coin in ("BTC", "ETH"):
        r = run_trend_test(cd.load(coin, "1D"), cd.load(coin, "1H"), coin, variant="plain")
        if r.get("status") != "ok":
            ok = False
            print(f"\n{coin}: {r.get('status')} {r.get('hint', '')}")
            continue
        print(f"\n{r['plain']}  ({r['from']} to {r['to']}, {r['days']} days, real hourly opens used on {r['hourly_exec_share_pct']}% of days)")
        for k, x in r["results"].items():
            for who, m in (("rule", x["strategy"]), ("hold", x["buy_and_hold"])):
                at = m.get("after_tax_cagr_pct")
                print(f"  {k:>6} {who}: yearly {m['cagr_pct']}%  worst drop {m['max_drawdown_pct']}%  trades {m['trades']}  "
                      f"time invested {m['time_invested_pct']}%" + (f"  after-tax yearly {at}% (example tax rates)" if at is not None else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
