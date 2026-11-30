"""Hidden bullish divergence in an uptrend, F&O stocks (30 Nov 2026, Amritpal on Bank Nifty: "There is a hidden bullish divergence here.
RSI makes lower low and price does not" -> "Can you check hidden bullish divergence in an uptrend in fno").

Signal (no look-ahead):
  lows = turns of the daily CLOSE line (the app's 1-day V turns, topbottom_backtest.confirmed_swings), known on the day the close turns up
  two successive lows 3-40 sessions apart: the later one HIGHER in price, RSI(14) LOWER at it  -> hidden bullish divergence
  uptrend = close > rising 200-day SMA (vs 20 sessions ago) and 50-SMA > 200-SMA, on the signal day
  variants: RSI at the second low >= 40 (stays in the bull zone); price within 5% of its 50-day high (a shallow pullback)
Measured from the signal-day close: return 5 / 10 / 20 sessions later, vs the same stock on ANY uptrend day (baseline) and vs Nifty 50.
Trade: buy-stop above the signal-day high, valid 3 sessions; stop = the low of the second-low day (min 1%, skip if > 12%);
  exits (a) 2R target or 15 sessions, (b) trail = close below the 10-EMA after a close above it. 0.2% cost a round trip.
Periods newest first: last 1y, 2023+, 2016-26. Current signals at the last bar. F&O list = data/universe/fno_stocks.csv. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, "..")); sys.path.insert(0, HERE)
import flag_volume as FV  # noqa: E402
import swing_pullback as SP  # noqa: E402
from topbottom_backtest import confirmed_swings  # noqa: E402

COST = 0.002


def rsi14(c):
    d = c.diff(); up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean(); dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def main():
    fno = set(pd.read_csv("data/universe/fno_stocks.csv").Symbol.str.strip())
    P = {k: v for k, v in FV.load().items() if k in fno}
    import yfinance as yf
    n50 = yf.download("^NSEI", start="2015-06-01", auto_adjust=True, progress=False)["Close"].squeeze(); n50.index = pd.to_datetime(n50.index).tz_localize(None)
    print(f"R| {len(P)} F&O stocks loaded", flush=True)
    S, BASE, TR, NOW = [], [], [], []
    for sym, x in P.items():
        c = x.CLOSE; o0, h0, l0, c0 = (x[k].to_numpy(float) for k in ("OPEN", "HIGH", "LOW", "CLOSE")); D = x.index; n = len(c0)
        s200 = c.rolling(200).mean(); s50 = c.rolling(50).mean()
        UP = ((c > s200) & (s200 > s200.shift(20)) & (s50 > s200)).to_numpy()
        r = rsi14(c).to_numpy(float); hi50 = x.HIGH.rolling(50).max().to_numpy(float)
        e10 = c.ewm(span=10, adjust=False).mean().to_numpy(float); below10 = c0 < e10
        nb = n50.reindex(D).ffill().to_numpy(float)
        _t, _b, piv = confirmed_swings(c0, 0.0)
        lows = [(ci, pi) for ci, pi, k, v in piv if k == "B"]
        for k in range(1, n - 20, 5):
            if UP[k] and k > 220:
                BASE.append(dict(d=D[k], r5=c0[k + 5] / c0[k] - 1, r10=c0[k + 10] / c0[k] - 1, r20=c0[k + 20] / c0[k] - 1))
        for (c1, p1), (c2, p2) in zip(lows, lows[1:]):
            if not (3 <= p2 - p1 <= 40) or c2 < 220 or not UP[c2]:
                continue
            if not (c0[p2] > c0[p1] and r[p2] < r[p1]):
                continue
            row = dict(sym=sym, d=D[c2], rsi2=r[p2], near=c0[c2] >= 0.95 * hi50[c2])
            for hh in (5, 10, 20):
                if c2 + hh < n:
                    row[f"r{hh}"] = c0[c2 + hh] / c0[c2] - 1; row[f"x{hh}"] = row[f"r{hh}"] - (nb[c2 + hh] / nb[c2] - 1)
            S.append(row)
            if c2 >= n - 3:
                NOW.append(f"{sym} ({D[c2]:%d %b}, lows {c0[p1]:.1f} -> {c0[p2]:.1f}, RSI {r[p1]:.0f} -> {r[p2]:.0f})")
            stop = l0[p2]
            for mode in ("2R", "trail"):
                t = SP.sim(o0, h0, l0, c0, c2, h0[c2] * 1.001, stop, mode, below10 if mode == "trail" else None, hold=15 if mode == "2R" else 60)
                if t:
                    j0, k2, e, px, st = t
                    TR.append(dict(sym=sym, d=D[j0], mode=mode, R=((px - e) / (e - st)) - COST * e / (e - st), pct=px / e - 1 - COST,
                                   rsi2=row["rsi2"], near=row["near"]))
    S = pd.DataFrame(S); B = pd.DataFrame(BASE); T = pd.DataFrame(TR)
    end = max(x.index[-1] for x in P.values())
    per = [(end - pd.DateOffset(years=1), "last 1y"), (pd.Timestamp("2023-01-01"), "2023+"), (pd.Timestamp("2016-01-01"), "2016-26")]
    for a, lab in per:
        b = B[B.d >= a]
        print(f"R| baseline any uptrend day {lab}: 5d {b.r5.mean() * 100:+.2f}% 10d {b.r10.mean() * 100:+.2f}% 20d {b.r20.mean() * 100:+.2f}% (up 20d {(b.r20 > 0).mean() * 100:.0f}%)", flush=True)
        for nm, m in (("all", S.d >= a), ("RSI2>=40", (S.d >= a) & (S.rsi2 >= 40)), ("near 50d high", (S.d >= a) & S.near),
                      ("RSI>=40 + near high", (S.d >= a) & (S.rsi2 >= 40) & S.near)):
            z = S[m]
            if not len(z):
                continue
            print(f"R|   hidden div {nm:20} n {len(z):5} | 5d {z.r5.mean() * 100:+.2f}% 10d {z.r10.mean() * 100:+.2f}% 20d {z.r20.mean() * 100:+.2f}% "
                  f"(up {(z.r20 > 0).mean() * 100:.0f}%) | vs Nifty 20d {z.x20.mean() * 100:+.2f} beat {(z.x20 > 0).mean() * 100:.0f}%", flush=True)
        for mode in ("2R", "trail"):
            for nm, m in (("all", T.mode.eq(mode) & (T.d >= a)), ("RSI>=40 + near high", T.mode.eq(mode) & (T.d >= a) & (T.rsi2 >= 40) & T.near)):
                z = T[m]
                if not len(z):
                    continue
                g = z.R[z.R > 0].sum(); l_ = -z.R[z.R < 0].sum()
                print(f"R|   trade {mode:5} {nm:20} n {len(z):5} won {(z.R > 0).mean() * 100:3.0f}% avg {z.R.mean():+.2f}R ({z.pct.mean() * 100:+.2f}%) PF {g / l_ if l_ else 9:.2f}", flush=True)
    print("R| signals at the last bars: " + ("; ".join(NOW) if NOW else "none"), flush=True)


if __name__ == "__main__":
    main()
