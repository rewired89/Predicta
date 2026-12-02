"""
Ken French Data Library loader (2026-12-02). Free, no key. Daily Fama-French 5 factors + momentum, stored in
`ff_daily` (values in PERCENT per day, as published). Used only to check whether a 'known' rule is real alpha or
just exposure to the famous factors (see models/trading/horizon/factor_alpha.py).
"""
import io
import logging
import re
import zipfile

import requests

from db.database import get_db

log = logging.getLogger("french_data")
BASE = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
FILES = {"ff5": "F-F_Research_Data_5_Factors_2x3_daily_CSV.zip", "mom": "F-F_Momentum_Factor_daily_CSV.zip"}
_DATE = re.compile(r"^\s*(\d{8})\s*,")
_DDL = """CREATE TABLE IF NOT EXISTS ff_daily (
    d TEXT PRIMARY KEY, mkt_rf REAL, smb REAL, hml REAL, rmw REAL, cma REAL, rf REAL, mom REAL)"""


def parse_csv(text: str, names: list) -> dict:
    """Rows that start with an 8-digit date; stops at the first non-date line after data begins. -99.99 = missing."""
    out, started = {}, False
    for line in text.splitlines():
        m = _DATE.match(line)
        if not m:
            if started:
                break
            continue
        started = True
        parts = [p.strip() for p in line.split(",")]
        d = f"{parts[0][:4]}-{parts[0][4:6]}-{parts[0][6:]}"
        vals = []
        for v in parts[1:1 + len(names)]:
            try:
                x = float(v)
            except ValueError:
                x = None
            vals.append(None if x is None or x <= -99 else x)
        out[d] = dict(zip(names, vals))
    return out


def _download(name: str) -> str:
    r = requests.get(BASE + FILES[name], timeout=60, headers={"User-Agent": "research-script"})
    r.raise_for_status()
    z = zipfile.ZipFile(io.BytesIO(r.content))
    return z.read(z.namelist()[0]).decode("latin-1")


def refresh() -> dict:
    ff5 = parse_csv(_download("ff5"), ["mkt_rf", "smb", "hml", "rmw", "cma", "rf"])
    mom = parse_csv(_download("mom"), ["mom"])
    return store(ff5, mom)


def store(ff5: dict, mom: dict) -> dict:
    n = 0
    with get_db() as conn:
        conn.execute(_DDL)
        for d, v in ff5.items():
            conn.execute("INSERT OR REPLACE INTO ff_daily (d,mkt_rf,smb,hml,rmw,cma,rf,mom) VALUES (?,?,?,?,?,?,?,?)",
                         (d, v["mkt_rf"], v["smb"], v["hml"], v["rmw"], v["cma"], v["rf"], (mom.get(d) or {}).get("mom")))
            n += 1
        last = conn.execute("SELECT MAX(d) m FROM ff_daily").fetchone()["m"]
    return {"status": "ok", "rows": n, "last_date": last}


def load() -> "pd.DataFrame":
    import pandas as pd
    with get_db() as conn:
        conn.execute(_DDL)
        rows = [dict(r) for r in conn.execute("SELECT * FROM ff_daily ORDER BY d")]
    return pd.DataFrame(rows)
