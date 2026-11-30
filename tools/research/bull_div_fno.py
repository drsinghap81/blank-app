"""Regular bullish divergence at a bottom, F&O stocks (30 Nov 2026, Amritpal: "I also see the bottom of those steep charts there was a
bullish divergence before they took off").

Signal (no look-ahead): two successive lows of the daily CLOSE line (1-day V turns), 3-40 sessions apart, the later one LOWER in price
and RSI(14) HIGHER at it; signal day = the day the second low is confirmed (the close turns up).
Contexts: ANY; DOWN = close below the 50-day SMA at the signal; OVERSOLD = RSI < 35 at the first low; LONG-UP = close > rising
200-day SMA (a pullback in a long uptrend, as Bank Nifty / ICICIBANK in Oct 2026).
Measured: return 20 / 60 sessions later vs ANY day in the same context (baseline); and how often a STEEP climb follows within 40
sessions (+10% in 20 sessions with R^2 >= 0.75, the definition Amritpal agreed for "steep") vs the baseline rate - i.e. is the
divergence an early warning of the take-off, or do we only notice it on the charts that took off?
Trade: buy-stop above the signal-day high (3 sessions), stop = the second low day's low (min 1%, skip > 12%), exits 2R/15 days
or a 10-EMA trail. 0.2% cost. Periods: last 1y, 2023+, 2016-26. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, "..")); sys.path.insert(0, HERE)
import flag_volume as FV  # noqa: E402
import swing_pullback as SP  # noqa: E402
from hidden_div_fno import rsi14  # noqa: E402
from topbottom_backtest import confirmed_swings  # noqa: E402

COST = 0.002


def main():
    fno = set(pd.read_csv("data/universe/fno_stocks.csv").Symbol.str.strip())
    P = {k: v for k, v in FV.load().items() if k in fno}
    print(f"R| {len(P)} F&O stocks loaded", flush=True)
    S, B, T, NOW = [], [], [], []
    for sym, x in P.items():
        c = x.CLOSE; o0, h0, l0, c0 = (x[k].to_numpy(float) for k in ("OPEN", "HIGH", "LOW", "CLOSE")); D = x.index; n = len(c0)
        s200 = c.rolling(200).mean(); s50 = c.rolling(50).mean().to_numpy(float)
        lup = ((c > s200) & (s200 > s200.shift(20))).to_numpy()
        r = rsi14(c).to_numpy(float)
        lc = np.log(c); tt = pd.Series(np.arange(n, dtype=float), index=c.index)
        r2 = (lc.rolling(20).corr(tt) ** 2).to_numpy(float); ret20 = (c / c.shift(20) - 1).to_numpy(float)
        steep = np.nan_to_num((ret20 >= 0.10) & (r2 >= 0.75)).astype(bool)
        st_ahead = pd.Series(steep[::-1]).rolling(40, min_periods=1).max().to_numpy()[::-1]       # steep at t..t+39
        st_next = np.r_[st_ahead[1:], 0].astype(bool)                                              # within the next 40 sessions
        e10 = c.ewm(span=10, adjust=False).mean().to_numpy(float); below10 = c0 < e10
        ctx = lambda k, r1: dict(down=bool(c0[k] < s50[k]), oversold=bool(r1 < 35), lup=bool(lup[k]))  # noqa: E731
        for k in range(220, n - 60, 3):
            B.append(dict(d=D[k], r20=c0[k + 20] / c0[k] - 1, r60=c0[k + 60] / c0[k] - 1, steep=st_next[k], **ctx(k, r[k])))
        _t, _b, piv = confirmed_swings(c0, 0.0)
        lows = [(ci, pi) for ci, pi, kk, v in piv if kk == "B"]
        for (c1, p1), (c2, p2) in zip(lows, lows[1:]):
            if not (3 <= p2 - p1 <= 40) or c2 < 220 or not (c0[p2] < c0[p1] and r[p2] > r[p1]):
                continue
            row = dict(sym=sym, d=D[c2], steep=bool(st_next[c2]), **ctx(c2, r[p1]))
            if c2 + 20 < n:
                row["r20"] = c0[c2 + 20] / c0[c2] - 1
            if c2 + 60 < n:
                row["r60"] = c0[c2 + 60] / c0[c2] - 1
            S.append(row)
            if c2 >= n - 3:
                NOW.append(f"{sym} ({D[c2]:%d %b}, lows {c0[p1]:.1f} -> {c0[p2]:.1f}, RSI {r[p1]:.0f} -> {r[p2]:.0f}{', below 50-SMA' if row['down'] else ''})")
            for mode in ("2R", "trail"):
                t = SP.sim(o0, h0, l0, c0, c2, h0[c2] * 1.001, l0[p2], mode, below10 if mode == "trail" else None, hold=15 if mode == "2R" else 60)
                if t:
                    j0, k2, e, px, st = t
                    T.append(dict(d=D[j0], ex=mode, R=((px - e) / (e - st)) - COST * e / (e - st), **{k_: row[k_] for k_ in ("down", "oversold", "lup")}))
    S, B, T = pd.DataFrame(S), pd.DataFrame(B), pd.DataFrame(T)
    end = max(x.index[-1] for x in P.values())
    for a, lab in ((end - pd.DateOffset(years=1), "last 1y"), (pd.Timestamp("2023-01-01"), "2023+"), (pd.Timestamp("2016-01-01"), "2016-26")):
        print(f"R| ===== {lab}", flush=True)
        for nm, f in (("ANY", lambda z: z.d >= a), ("DOWN (below 50-SMA)", lambda z: (z.d >= a) & z.down), ("OVERSOLD (RSI<35 at 1st low)", lambda z: (z.d >= a) & z.oversold),
                      ("DOWN + OVERSOLD", lambda z: (z.d >= a) & z.down & z.oversold), ("LONG-UP pullback (>200 rising)", lambda z: (z.d >= a) & z.lup & z.down)):
            s, b = S[f(S)], B[f(B)]
            if not len(s):
                continue
            s20 = s.dropna(subset=["r20"]); s60 = s.dropna(subset=["r60"])
            print(f"R| {nm:31} div n {len(s):5}: 20d {s20.r20.mean() * 100:+.2f}% (up {(s20.r20 > 0).mean() * 100:.0f}%) 60d {s60.r60.mean() * 100:+.2f}% | "
                  f"any such day: 20d {b.r20.mean() * 100:+.2f}% (up {(b.r20 > 0).mean() * 100:.0f}%) 60d {b.r60.mean() * 100:+.2f}% | "
                  f"steep climb within 40d: div {s.steep.mean() * 100:.1f}% vs any day {b.steep.mean() * 100:.1f}%", flush=True)
            for mode in ("2R", "trail"):
                z = T[f(T) & T.ex.eq(mode)]
                if len(z):
                    g = z.R[z.R > 0].sum(); l_ = -z.R[z.R < 0].sum()
                    print(f"R|    trade {mode:5} n {len(z):5} won {(z.R > 0).mean() * 100:3.0f}% avg {z.R.mean():+.2f}R PF {g / l_ if l_ else 9:.2f}", flush=True)
    print("R| bullish divergences now: " + ("; ".join(NOW) if NOW else "none"), flush=True)


if __name__ == "__main__":
    main()
