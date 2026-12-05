"""Momentum 20 SMA landing - WATCH LIST + forward record (5 Dec 2026, Amritpal: "Ok provide me watchlist of such stocks in app").
Tested in claude/sma20-landing-swing-test.md (tools/research/sma_landing_periods.py): on stocks the Momentum system holds, buying the close
of a landing on a rising 20 SMA and selling the 10th close after made +1.65% a trade in 2016-22 and +0.72% in 2023-26 (any-day baseline
+0.64% / +0.58%), but -3.8% in 2026 and -3.5% in 2025 - a timing aid for Momentum stocks, NOT a tested standalone system.
  Momentum holding : the live route of tools/research/ath_confirm_test.py (monthly ATH close after a 24+ month base, buy above the next
                     day's high, out on a weekly close under the 30-week SMA), held today
  landing (band)   : 5 Dec 2026 (Amritpal: "Keep a 20 sma low high band"): band = 20 SMA of the highs / 20 SMA of the lows; 20 SMA rising
                     (above its value 5 sessions ago); the low enters the band (<= 20 SMA of highs); the close holds above the 20 SMA of lows;
                     close in the upper half of the day's range; a push first (highest high of the 20 sessions before >= band top x 1.04).
                     Backtest (tools/research/sma_landing_band.py), Momentum holdings, 10-day hold: +1.34% / +0.75% a trade (2016-22 / 2023-26)
                     vs +1.65% / +0.72% for the single-line version and +0.64% / +0.58% for any day; 2025 -4.1%, 2026 -2.4%
  trade            : buy at the landing close; sell at the 10th close after (no stop in the test; the card suggests watching a close
                     3% under the 20 SMA)
Rows (latest close): 'landed' (today), 'active' (landed 1-9 sessions ago - day n of 10), 'near' (Momentum stock 1-3% above a rising
20 SMA after a push - may land next). Forward record: every landing goes into data/scan/momentum_landing_log.json once and is closed
at its 10th close. NSE (Yahoo), >= Rs 20 cr/day. Output data/scan/momentum_landing.json."""
import json
import os
import sys
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, "research")); sys.path.insert(0, HERE)
import ath_confirm_test as AC  # noqa: E402
from global_universe import symbols  # noqa: E402

ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "data", "scan", "momentum_landing.json"); LOG = os.path.join(ROOT, "data", "scan", "momentum_landing_log.json")
HOLD = 10
AC.KEEP_OPEN = True


def scan(sym, x, reg):
    T = [t for t in AC.trades_for(sym, x, reg) if t["sys"] == "mom" and t["v"] == "C" and t.get("open")]
    if not T:
        return [], None
    since = T[-1]["d"]; n = len(x)
    o, h, l, c = (x[k].values.astype(float) for k in "OHLC")
    s20 = x.C.rolling(20).mean().values; hh20 = x.H.rolling(20).max().values; val = (x.C * x.V).rolling(20).mean().values
    sH = x.H.rolling(20).mean().values; sL = x.L.rolling(20).mean().values
    if val[-1] < 2e8:
        return [], None
    a = x.index.searchsorted(since)
    out = []; last = -99
    for i in range(max(a, n - HOLD - 30), n):
        if i - last < 5 or not s20[i] > s20[i - 5]:
            continue
        rng = h[i] - l[i]
        if l[i] <= sH[i] and c[i] >= sL[i] and hh20[i - 1] >= sH[i] * 1.04 and rng > 0 and c[i] >= l[i] + 0.5 * rng:
            last = i
            out.append(i)
    rows = []
    for i in out:
        age = n - 1 - i
        if age > HOLD:
            continue
        rows.append(dict(symbol=sym, status="landed" if age == 0 else "done" if age == HOLD else "active", land=str(x.index[i].date()), buy=round(c[i], 2), s20=round(s20[i], 2),
                         push_pct=round((hh20[i - 1] / sH[i] - 1) * 100, 1), day=age, sell_after=HOLD - age, now=round(c[-1], 2),
                         pnl_pct=round((c[-1] / c[i] - 1) * 100, 2), watch_stop=round(sL[-1] * 0.97, 2), band=[round(sL[-1], 2), round(sH[-1], 2)], mom_since=str(since.date()), i=i))
    near = None
    if not rows and s20[-1] > s20[-6] and hh20[-1] >= sH[-1] * 1.04 and sH[-1] < l[-1] <= sH[-1] * 1.02:
        near = dict(symbol=sym, status="near", gap_pct=round((l[-1] / sH[-1] - 1) * 100, 1), s20=round(sH[-1], 2), now=round(c[-1], 2),
                    push_pct=round((hh20[-1] / sH[-1] - 1) * 100, 1), mom_since=str(since.date()), band=[round(sL[-1], 2), round(sH[-1], 2)], i=None)
    return rows, near


def _js(o):
    return o.item() if hasattr(o, "item") else str(o)          # numpy numbers -> plain JSON


def bars(x, k=75):
    """[date, high, low, close, open, 20 SMA of highs, 20 SMA of lows] - the band."""
    z = x.tail(k); a = x.H.rolling(20).mean().tail(k); b = x.L.rolling(20).mean().tail(k)
    R = lambda v: None if np.isnan(v) else round(float(v), 2)  # noqa: E731
    return [[str(d.date()), round(r.H, 2), round(r.L, 2), round(r.C, 2), round(r.O, 2), R(m), R(q)] for d, r, m, q in zip(z.index, z.itertuples(), a, b)]


def main():
    nif = yf.download("^NSEI", start="2004-01-01", auto_adjust=True, progress=False)["Close"].squeeze(); nif.index = pd.to_datetime(nif.index).tz_localize(None)
    reg = (nif > nif.rolling(200).mean()).to_dict()
    tick = list(symbols("NSE").ticker)
    if os.environ.get("PILOT"):
        tick = sorted(tick)[:200]
    rows, nears, P = [], [], {}
    for i0 in range(0, len(tick), 150):
        ch = tick[i0:i0 + 150]; d = None
        for _ in range(3):
            try:
                d = yf.download(ch, start="2005-01-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
            except Exception:  # noqa: BLE001
                time.sleep(15)
        if d is None or d.empty:
            continue
        for t in ch:
            try:
                x = pd.DataFrame({"O": d["Open"][t], "H": d["High"][t], "L": d["Low"][t], "C": d["Close"][t], "V": d["Volume"][t]}).dropna()
            except Exception:  # noqa: BLE001
                continue
            x = x[(x.C > 0) & (x.O > 0)]
            if len(x) < 400:
                continue
            x.index = pd.to_datetime(x.index).tz_localize(None); s = t.replace(".NS", "")
            try:
                R, N = scan(s, x, reg)
            except Exception:  # noqa: BLE001
                continue
            for r in R:
                r.pop("i"); r["bars"] = bars(x); r["mark"] = len(r["bars"]) - 1 - r["day"]
            if N:
                N.pop("i"); N["bars"] = bars(x); nears.append(N)
            rows += R
            if R:
                P[s] = x
        print(f"scanned {i0 + len(ch)} / {len(tick)}: {len(rows)} landings, {len(nears)} near", flush=True)
    asof = max((x.index[-1] for x in P.values()), default=None)
    rows.sort(key=lambda r: (r["day"], -r["push_pct"]))
    nears.sort(key=lambda r: r["gap_pct"])
    # forward record
    try:
        log = json.load(open(LOG))
    except Exception:  # noqa: BLE001
        log = []
    have = {(e["symbol"], e["land"]) for e in log}
    for r in rows:
        if (r["symbol"], r["land"]) not in have:
            log.append(dict(symbol=r["symbol"], land=r["land"], buy=r["buy"], state="open"))
    for e in log:
        if e["state"] != "open":
            continue
        r = next((q for q in rows if q["symbol"] == e["symbol"] and q["land"] == e["land"]), None)
        if r:
            e["now"] = r["now"]; e["day"] = r["day"]
        if (r and r["status"] == "done") or not r:   # the 10th close (or the Momentum holding ended / no data: last price seen)
            e["state"] = "closed"; e["sell"] = e.get("now"); e["ret_pct"] = round((e["sell"] / e["buy"] - 1) * 100 - 0.4, 2) if e.get("sell") else None
    C = [e for e in log if e["state"] == "closed" and e.get("ret_pct") is not None]
    rec = dict(n=len(log), closed=len(C), won=sum(e["ret_pct"] > 0 for e in C), avg_pct=round(sum(e["ret_pct"] for e in C) / len(C), 2) if C else None)
    json.dump(dict(generated=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), asof=str(asof.date()) if asof is not None else None,
                   hold=HOLD, rows=rows, near=nears[:25], record=rec, recent=[e for e in log if e["state"] == "closed"][-15:][::-1]),
              open(OUT, "w"), separators=(",", ":"), default=_js)
    json.dump(log[-600:], open(LOG, "w"), indent=0, default=_js)
    print(f"momentum landing: {len(rows)} active / landed, {len(nears)} near, record {rec}")


if __name__ == "__main__":
    main()
