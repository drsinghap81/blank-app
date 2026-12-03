"""Download 1-minute Sensex weekly option data (expiry days only) from ICICI Direct Breeze - for the Sensex expiry-day straddle test
(4 Dec 2026, Amritpal: "What about Sensex" -> "I will do ... set it up").

Runs on YOUR computer, next to fetch_intraday.py (it reuses its login: keys.txt stays where it is, never shared).

  python fetch_sensex.py --probe                 # a few calls: checks Breeze has BSE Sensex index + option history
  python fetch_sensex.py --from 2024-01-01       # every weekly expiry since then (about 6,000 calls = 2 days of Breeze's limit)

For each week it finds the Sensex weekly expiry day (Friday until 2024, Tuesday in 2025 until August, Thursday from September
2025; a holiday moves it to the trading day before; if none of those has data it tries the other weekdays), then saves that
day's 1-minute candles: the index and CE / PE for strikes ATM +- 10 x 100 (ATM = the index at 09:20).
Files: out/SENSEX/<expiry>/INDEX.csv and <CE|PE><strike>.csv. Safe to stop and re-run (done weeks are listed in out/SENSEX/_weeks.txt).
"""
import argparse
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

import fetch_intraday as F

CODE = "BSESEN"          # Breeze stock code of the S&P BSE Sensex
STEP = 100


def get(b, lim, d, product, expiry=None, right="", strike=""):
    lim.wait()
    kw = dict(interval="1minute", from_date=F.iso(d, 9, 0), to_date=F.iso(d, 15, 30), stock_code=CODE)
    if product == "cash":
        kw.update(exchange_code="BSE", product_type="cash")
    else:
        kw.update(exchange_code="BFO", product_type="options", expiry_date=F.iso(expiry, 7, 0), right=right, strike_price=str(int(strike)))
    r = None
    for _ in range(3):
        try:
            r = b.get_historical_data_v2(**kw); break
        except Exception as ex:  # noqa: BLE001
            r = {"Error": str(ex)}
    if r and r.get("Error") and not r.get("Success"):
        F.log("Breeze reply:", product, d, right, strike, str(r.get("Error"))[:160])
    if not r or not r.get("Success"):
        return None
    df = pd.DataFrame(r["Success"])
    keep = [c for c in ("datetime", "open", "high", "low", "close", "volume", "open_interest") if c in df]
    return df[keep].drop_duplicates("datetime")


def expected(monday):
    """weekday of the Sensex weekly expiry for that week (0 = Monday)."""
    if monday < date(2025, 1, 1):
        return 4
    if monday < date(2025, 9, 1):
        return 1
    return 3


def atm_of(ix):
    t = pd.to_datetime(ix["datetime"])
    row = ix[t.dt.strftime("%H:%M") >= "09:20"]
    px = float((row if len(row) else ix).iloc[0]["close"])
    return round(px / STEP) * STEP


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", default="2024-01-01")
    ap.add_argument("--to", default=str(date.today()))
    ap.add_argument("--strikes", type=int, default=10)
    ap.add_argument("--probe", action="store_true")
    a = ap.parse_args()
    b, lim = F.connect(), F.Limiter()
    root = F.HERE / "out" / "SENSEX"; root.mkdir(parents=True, exist_ok=True)
    donef = root / "_weeks.txt"; done = set(donef.read_text().split()) if donef.exists() else set()
    d0 = date.fromisoformat(a.frm); d1 = min(date.fromisoformat(a.to), date.today() - timedelta(days=1))
    mon = d0 - timedelta(days=d0.weekday())
    weeks = []
    while mon <= d1:
        weeks.append(mon); mon += timedelta(days=7)
    weeks = weeks[::-1]                                   # newest first
    if a.probe:
        weeks = weeks[:2] + weeks[len(weeks) // 2:len(weeks) // 2 + 1] + weeks[-1:]
    for mon in weeks:
        if str(mon) in done and not a.probe:
            continue
        w = expected(mon)
        cand = [mon + timedelta(days=w - i) for i in range(0, 3) if w - i >= 0] + [mon + timedelta(days=k) for k in range(5) if k > w or k < w - 2]
        found = None
        for d in cand:
            if d > d1:
                continue
            ix = get(b, lim, d, "cash")
            if ix is None or len(ix) < 50:
                continue                                  # no trading that day
            k = atm_of(ix)
            ce = get(b, lim, d, "options", d, "call", k)
            if ce is not None and len(ce) > 50:
                found = (d, ix, k, ce); break
        if not found:
            F.log(f"SENSEX week of {mon}: no weekly expiry found"); done.add(str(mon))
            if not a.probe:
                donef.write_text("\n".join(sorted(done)))
            continue
        d, ix, k, ce = found
        folder = root / str(d); folder.mkdir(exist_ok=True)
        ix.to_csv(folder / "INDEX.csv", index=False); ce.to_csv(folder / f"CE{int(k)}.csv", index=False)
        if a.probe:
            pe = get(b, lim, d, "options", d, "put", k)
            F.log(f"PROBE SENSEX expiry {d}: index {len(ix)} candles, CE{k} {len(ce)}, PE{k} {0 if pe is None else len(pe)} candles - OK")
            continue
        got = 2
        for i in range(-a.strikes, a.strikes + 1):
            for rt, right in (("CE", "call"), ("PE", "put")):
                s = k + i * STEP; f = folder / f"{rt}{int(s)}.csv"
                if f.exists():
                    continue
                df = get(b, lim, d, "options", d, right, s)
                if df is None:
                    f.write_text("")
                else:
                    df.to_csv(f, index=False); got += 1
        done.add(str(mon)); donef.write_text("\n".join(sorted(done)))
        F.log(f"SENSEX {d}: {got} files   (calls today {lim.calls})")
    print("Done.")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        import traceback
        F.log("ERROR:", traceback.format_exc()[-1500:])
