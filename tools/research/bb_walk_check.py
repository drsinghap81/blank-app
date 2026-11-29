"""Bollinger band walk, allowing a missed candle (30 Nov 2026, Amritpal: "Check that if a candle closes above or below a bb next 4-5
candles walks on the band or not, it can be one of them can't but you neglect that" - the 1 Nov test (claude/bollinger-band-walk.md)
counted only unbroken runs of touches).
Event: a daily CLOSE above the upper band (20, 2) after a close inside it (fresh); mirror: a close below the lower band.
Next 5 candles: how many TOUCH the band (upper: high >= that day's upper band; lower: low <= lower band) and how many CLOSE beyond it.
  walk 5 = all 5 touch; walk 4/5 = at least 4 of 5 (one miss allowed); walk 3/4 = at least 3 of the next 4; 0-1 of 5 = no walk.
Also "near": high within 0.25 standard deviations of the upper band (a near miss counts).
Base rate: the same count after a random day whose close is above the middle band (upper) / below it (lower).
Forward return from the event close: 5, 10, 20 days (and the same horizon's average on all days).
Markets (Yahoo daily, 2007 ->): Nifty, Bank Nifty, liquid NSE stocks (>= Rs 10 cr a day at the event), BTC, ETH (2016 ->).
Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ema_band_ath as E  # noqa: E402


def events(h, l, c, val=None, minval=None, start=None, D=None):
    m = pd.Series(c).rolling(20).mean().to_numpy(); sd = pd.Series(c).rolling(20).std(ddof=0).to_numpy()
    up, lo = m + 2 * sd, m - 2 * sd; n = len(c); out = []
    for i in range(21, n - 21):
        if start is not None and D[i] < start:
            continue
        if val is not None and not val[i] >= minval:
            continue
        for side in (1, -1):
            if side > 0:
                ev = c[i] > up[i] and c[i - 1] <= up[i - 1]
                base = c[i] > m[i] and not ev
            else:
                ev = c[i] < lo[i] and c[i - 1] >= lo[i - 1]
                base = c[i] < m[i] and not ev
            if not (ev or base):
                continue
            k = np.arange(i + 1, i + 6)
            if side > 0:
                t = h[k] >= up[k]; near = h[k] >= up[k] - 0.25 * sd[k]; cl = c[k] > up[k]
            else:
                t = l[k] <= lo[k]; near = l[k] <= lo[k] + 0.25 * sd[k]; cl = c[k] < lo[k]
            out.append((side, bool(ev), int(t.sum()), int(t[:4].sum()), int(near.sum()), int(cl.sum()),
                        c[i + 5] / c[i] - 1, c[i + 10] / c[i] - 1, c[i + 20] / c[i] - 1, int(t[0]), int(t[:2].sum()),
                        c[i + 7] / c[i + 2] - 1, c[i + 12] / c[i + 2] - 1, c[i + 20] / c[i + 2] - 1))
    return out


def report(name, rows):
    T = pd.DataFrame(rows, columns=["side", "ev", "t5", "t4", "near", "cl", "f5", "f10", "f20", "t1", "t2", "g5", "g10", "g18"])
    for side, lab in ((1, "UPPER (close above the upper band)"), (-1, "LOWER (close below the lower band)")):
        S = T[T.side == side]; ev = S[S.ev]; bs = S[~S.ev]
        if len(ev) < 10:
            continue
        def dist(X):
            return (f"5/5 {(X.t5 == 5).mean() * 100:3.0f}% | 4+/5 {(X.t5 >= 4).mean() * 100:3.0f}% | 3+/4 {(X.t4 >= 3).mean() * 100:3.0f}% | "
                    f"3+/5 {(X.t5 >= 3).mean() * 100:3.0f}% | 0-1/5 {(X.t5 <= 1).mean() * 100:3.0f}% | near 4+/5 {(X.near >= 4).mean() * 100:3.0f}% | "
                    f"avg touches {X.t5.mean():.1f}/5, closes beyond {X.cl.mean():.1f}/5")
        print(f"R| {name} {lab}: {len(ev)} events", flush=True)
        print(f"R|   after the event : {dist(ev)}", flush=True)
        print(f"R|   random day (base): {dist(bs)}", flush=True)
        # what the first 1-2 candles tell you (known at the close of candle 1 / 2) - no look-ahead
        for nm, X in (("1st candle touches", ev[ev.t1 == 1]), ("1st misses", ev[ev.t1 == 0]), ("2 of first 2 touch", ev[ev.t2 == 2]),
                      ("1 of first 2", ev[ev.t2 == 1]), ("0 of first 2", ev[ev.t2 == 0])):
            if len(X):
                sg = 1 if side > 0 else -1
                print(f"R|   EARLY {nm:19} n {len(X):6} ({len(X) / len(ev) * 100:3.0f}%) | walk 4+/5 {(X.t5 >= 4).mean() * 100:3.0f}% | 0-1/5 {(X.t5 <= 1).mean() * 100:3.0f}% | "
                      f"from candle-2 close: 5d {X.g5.mean() * 100:+5.2f}% 10d {X.g10.mean() * 100:+5.2f}% 18d {X.g18.mean() * 100:+5.2f}% "
                      f"(in the band's direction {((X.g10 * sg) > 0).mean() * 100:.0f}% at 10d)", flush=True)
        for nm, X in (("walk 4+/5", ev[ev.t5 >= 4]), ("2-3 of 5", ev[(ev.t5 >= 2) & (ev.t5 <= 3)]), ("0-1 of 5", ev[ev.t5 <= 1]), ("all events", ev), ("all days", S)):
            if len(X):
                print(f"R|   {nm:11} n {len(X):6} | fwd 5d {X.f5.mean() * 100:+5.2f}% 10d {X.f10.mean() * 100:+5.2f}% 20d {X.f20.mean() * 100:+5.2f}% "
                      f"(20d up {(X.f20 > 0).mean() * 100:.0f}%)", flush=True)


def yh(t, start):
    d = yf.download(t, start=start, progress=False, auto_adjust=False)
    d.columns = [x[0] if isinstance(x, tuple) else x for x in d.columns]
    return d[["High", "Low", "Close"]].dropna()


def chart_data(d, tail=500):
    """Bank Nifty: last `tail` days with bands and every event, its touches in the next 5 days (for the app chart)."""
    import json
    h, l, c = d.High.to_numpy(float), d.Low.to_numpy(float), d.Close.to_numpy(float)
    m = pd.Series(c).rolling(20).mean().to_numpy(); sd = pd.Series(c).rolling(20).std(ddof=0).to_numpy(); up, lo = m + 2 * sd, m - 2 * sd
    n = len(c); a = n - tail; rows = []
    for i in range(a, n):
        ev = 0; t5 = None
        if i >= 21 and c[i] > up[i] and c[i - 1] <= up[i - 1]:
            ev = 1
        elif i >= 21 and c[i] < lo[i] and c[i - 1] >= lo[i - 1]:
            ev = -1
        if ev and i + 5 < n:
            k = np.arange(i + 1, i + 6); t5 = int((h[k] >= up[k]).sum()) if ev > 0 else int((l[k] <= lo[k]).sum())
        rows.append([str(d.index[i].date()), round(float(d.Open.iloc[i]), 1), round(h[i], 1), round(l[i], 1), round(c[i], 1), round(up[i], 1), round(m[i], 1), round(lo[i], 1), ev, t5])
    print("R| CHARTJSON " + json.dumps(rows, separators=(",", ":")), flush=True)


def main():
    dbn = yf.download("^NSEBANK", start="2023-01-01", progress=False, auto_adjust=False)
    dbn.columns = [x[0] if isinstance(x, tuple) else x for x in dbn.columns]
    chart_data(dbn[["Open", "High", "Low", "Close"]].dropna())
    for nm, t, st in (("Nifty", "^NSEI", "2007-01-01"), ("Bank Nifty", "^NSEBANK", "2007-01-01"), ("BTC", "BTC-USD", "2016-01-01"), ("ETH", "ETH-USD", "2018-01-01")):
        d = yh(t, st)
        report(nm, events(d.High.to_numpy(float), d.Low.to_numpy(float), d.Close.to_numpy(float)))
    if os.environ.get("PILOT"):
        return
    data = E.load(); rows = []
    for s, x in data.items():
        val = (x.C * x.V).rolling(20).mean().to_numpy()
        rows += events(x.H.to_numpy(float), x.L.to_numpy(float), x.C.to_numpy(float), val, 1e8, pd.Timestamp("2008-01-01"), x.index)
    report(f"NSE stocks ({len(data)}, >= Rs 10 cr/day)", rows)


if __name__ == "__main__":
    main()
