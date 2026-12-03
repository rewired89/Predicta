import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from datetime import datetime, timedelta, timezone
from fetchers import alpaca

# Fake Alpaca: weekday bars for the last 90 days, returned like the real API with sort=asc + limit: the OLDEST `limit` from `start`.
today = datetime.now(timezone.utc).date()
bars = []
d = today - timedelta(days=90)
while d <= today:
    if d.weekday() < 5:
        bars.append({"t": f"{d.isoformat()}T05:00:00Z", "c": 100.0})
    d += timedelta(days=1)
def fake_get(url, params=None):
    out = [b for b in bars if b["t"][:10] >= params["start"]]
    return {"bars": out[: params["limit"]]}
alpaca._get = fake_get

latest = bars[-1]["t"][:10]
got5 = alpaca.get_daily_bars("SPY", days=5)
got30 = alpaca.get_daily_bars("SPY", days=30)
print("days=5 newest (fixed):", got5[-1]["t"][:10], "| days=30 newest:", got30[-1]["t"][:10], "| true newest:", latest)
assert got30[-1]["t"][:10] == latest          # the value the High Value after-close guard now uses
assert got5[-1]["t"][:10] == latest           # fixed: small `days` now returns the NEWEST bars too
assert len(got5) == 5 and len(got30) <= 30
for n in (5, 10, 20, 25, 60):                  # every size the engines use: newest bar present, at most n bars
    g = alpaca.get_daily_bars("SPY", days=n)
    assert g[-1]["t"][:10] == latest and len(g) <= n and len(g) >= min(n, 14), n   # window length caps large n
assert alpaca.get_daily_bars("SPY", days=400)[-1]["t"][:10] == latest   # window shorter than `days`: returns all, newest included
print("daily bars window test OK")

# ordering, thin history, holiday gaps, empty answers (Kimi review)
g = alpaca.get_daily_bars("SPY", days=25)
ts = [b["t"] for b in g]
assert ts == sorted(ts) and len(set(ts)) == len(ts)                      # ascending, no duplicates
full = list(bars)
bars[:] = full[-3:]                                                       # brand-new symbol: only 3 bars exist
assert len(alpaca.get_daily_bars("NEW", days=25)) == 3
bars[:] = [b for i, b in enumerate(full) if i not in (len(full) - 3, len(full) - 8)]   # two missing weekdays (holidays)
g = alpaca.get_daily_bars("SPY", days=20)
assert g[-1]["t"][:10] == latest and len(g) == 20
bars[:] = []
assert alpaca.get_daily_bars("NONE", days=25) == []                       # no data: empty list, never an error
alpaca._get = lambda url, params=None: {"bars": None}                     # Alpaca's explicit null
assert alpaca.get_daily_bars("NULL", days=25) == []
alpaca._get = lambda url, params=None: {"error": "boom"}
assert alpaca.get_daily_bars("ERR", days=25) == []
print("daily bars edge cases OK")

# completed_only: today's bar is dropped before the 16:00 ET close, kept after; premarket/other days unaffected
from datetime import datetime as _dt
from zoneinfo import ZoneInfo
et = ZoneInfo("America/New_York")
bars[:] = []
d = today - timedelta(days=40)
while d <= today:
    if d.weekday() < 5:
        bars.append({"t": f"{d.isoformat()}T05:00:00Z", "c": 100.0})
    d += timedelta(days=1)
alpaca._get = fake_get
newest = bars[-1]["t"][:10]
today_in_bars = newest == today.isoformat()
def at(h, m=0, day=None):
    day = day or (_dt.fromisoformat(newest).date())
    return _dt(day.year, day.month, day.day, h, m, tzinfo=et)
alpaca._et_now = lambda: at(11)
g = alpaca.get_daily_bars("SPY", days=10)
assert g[-1]["t"][:10] < newest and len(g) == 10                          # 11:00 ET: today's partial bar left out, still 10 bars
assert alpaca.get_daily_bars("SPY", days=10, completed_only=False)[-1]["t"][:10] == newest
alpaca._et_now = lambda: at(16, 5)
assert alpaca.get_daily_bars("SPY", days=10)[-1]["t"][:10] == newest      # after the close: kept (High Value after-close guard needs it)
alpaca._et_now = lambda: at(8, 3)
full_bars = list(bars)
bars[:] = full_bars[:-1]                                                  # premarket: today has no bar yet
assert alpaca.get_daily_bars("SPY", days=10)[-1]["t"][:10] == full_bars[-2]["t"][:10]   # 8:03 AM scans: nothing dropped, last finished day kept
bars[:] = full_bars
nxt = _dt.fromisoformat(newest).date() + timedelta(days=1)
alpaca._et_now = lambda: at(11, 0, nxt)
assert alpaca.get_daily_bars("SPY", days=10)[-1]["t"][:10] == newest      # newest bar is yesterday's: untouched
print("completed_only tests OK")
