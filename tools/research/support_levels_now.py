"""Current daily and weekly support levels for the put-at-support list (2 Dec 2026, Amritpal: "What are there current major support
levels. Can you look for daily or weekly supports"). Yahoo prices (split-adjusted, not dividend-adjusted, so levels match the chart).
Daily swing low = lowest low of 10 sessions each side (last 250 sessions); weekly swing low = lowest low of 4 weeks each side (last 3
years). Levels within 1.5% of each other are merged (the number of touches shown). The tested rule's support = nearest daily swing low
3-15% under the price. Also the 200-day average and 30-week average. Prints R| lines."""
import numpy as np
import pandas as pd
import yfinance as yf

NAMES = ["BHARTIARTL", "SBIN", "TATASTEEL", "COALINDIA", "ITC", "HINDALCO", "SUNPHARMA", "DRREDDY", "M&M", "EICHERMOT", "ICICIBANK", "TCS"]


def swings(lo, k):
    out = []
    v = lo.values
    for i in range(k, len(v) - k):
        if v[i] == v[i - k:i + k + 1].min():
            out.append((lo.index[i], float(v[i])))
    return out


def merge(lv):
    lv = sorted(lv, key=lambda x: x[1]); out = []
    for d, p in lv:
        if out and p <= out[-1][1] * 1.015:
            out[-1][2].append(d); out[-1][1] = (out[-1][1] * (len(out[-1][2]) - 1) + p) / len(out[-1][2])
        else:
            out.append([d, p, [d]])
    return out


def main():
    X = yf.download([n + ".NS" for n in NAMES], period="4y", auto_adjust=False, progress=False, group_by="ticker")
    for n in NAMES:
        x = X[n + ".NS"].dropna()
        c = float(x.Close.iloc[-1]); asof = x.index[-1].date()
        d = x.iloc[-250:]
        ds = [s for s in swings(d.Low, 10) if s[1] < c]
        w = x.resample("W-FRI").agg({"Low": "min", "Close": "last"}).dropna().iloc[-156:]
        ws = [s for s in swings(w.Low, 4) if s[1] < c]
        dm = sorted(merge(ds), key=lambda z: -z[1])[:4]; wm = sorted(merge(ws), key=lambda z: -z[1])[:3]
        rule = [s for s in ds if c * 0.85 <= s[1] <= c * 0.97]
        rl = max(rule, key=lambda s: s[1]) if rule else None
        s200 = float(x.Close.rolling(200).mean().iloc[-1]); s30 = float(w.Close.rolling(30).mean().iloc[-1])
        f = lambda z: f"{z[1]:.1f} ({(z[1] / c - 1) * 100:+.1f}%, {', '.join(str(t.date()) for t in z[2][-3:])}{' x' + str(len(z[2])) if len(z[2]) > 1 else ''})"  # noqa: E731
        print(f"R| {n} close {c:.1f} ({asof}) | rule support {rl[1]:.1f} ({(rl[1] / c - 1) * 100:+.1f}%, {rl[0].date()})" if rl else f"R| {n} close {c:.1f} ({asof}) | rule support none in 3-15% (use 10% under: {c * 0.9:.1f})", flush=True)
        print(f"R|   daily swing lows: " + " | ".join(f(z) for z in dm), flush=True)
        print(f"R|   weekly swing lows: " + " | ".join(f(z) for z in wm), flush=True)
        print(f"R|   200-day avg {s200:.1f} ({(s200 / c - 1) * 100:+.1f}%) | 30-week avg {s30:.1f} ({(s30 / c - 1) * 100:+.1f}%) | 52-wk low {float(x.Low.iloc[-250:].min()):.1f}", flush=True)


if __name__ == "__main__":
    main()
