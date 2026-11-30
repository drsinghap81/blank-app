"""Hidden bullish divergence in an uptrend, F&O stocks (30 Nov 2026, Amritpal on Bank Nifty: "There is a hidden bullish divergence here.
RSI makes lower low and price does not" -> "Can you check hidden bullish divergence in an uptrend in fno").

Signal (no look-ahead):
  lows = turns of the daily CLOSE line (the app's 1-day V turns, topbottom_backtest.confirmed_swings), known on the day the close turns up
  two successive lows 3-40 sessions apart: the later one HIGHER in price, RSI(14) LOWER at it  -> hidden bullish divergence
  uptrend = close > rising 200-day SMA (vs 20 sessions ago) and 50-SMA > 200-SMA, on the signal day
  variants: RSI at the second low >= 40 (stays in the bull zone); price within 5% of its 50-day high (a shallow pullback)
  STEEP (30 Nov 2026, Amritpal: "not in steep uptrend as I pasted for bank nifty"): 30-EMA up >= 6% over 20 sessions, both lows closing
  above the 30-EMA, RSI >= 60 at both lows, each low >= 1% under the high before it (a real dip) -> also STEEP10 (EMA up >= 10%)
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
    S, BASE, TR, NOW, PR = [], [], [], [], []
    for sym, x in P.items():
        c = x.CLOSE; o0, h0, l0, c0 = (x[k].to_numpy(float) for k in ("OPEN", "HIGH", "LOW", "CLOSE")); D = x.index; n = len(c0)
        s200 = c.rolling(200).mean(); s50 = c.rolling(50).mean()
        UP = ((c > s200) & (s200 > s200.shift(20)) & (s50 > s200)).to_numpy()
        r = rsi14(c).to_numpy(float); hi50 = x.HIGH.rolling(50).max().to_numpy(float)
        e30 = c.ewm(span=30, adjust=False).mean().to_numpy(float); e30u = e30 / np.roll(e30, 20) - 1; e30u[:20] = np.nan
        hi10 = c.rolling(10).max().to_numpy(float)
        # 30 Nov 2026 (Amritpal: "First row is only steep" - BN and MOTILALOFS, not ICICIBANK / DRREDDY): steep = PRICE itself climbing
        # steadily: +10% or more over 20 sessions AND log-close vs time R^2 >= 0.75 over those 20 sessions (a straight climb, not one jump)
        lc = np.log(c); tt = pd.Series(np.arange(n, dtype=float), index=c.index)
        r2 = (lc.rolling(20).corr(tt) ** 2).to_numpy(float); ret20 = (c / c.shift(20) - 1).to_numpy(float)
        steepP = (ret20 >= 0.10) & (r2 >= 0.75)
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
            dip = lambda p: c0[p] <= 0.99 * hi10[p]  # noqa: E731
            base_st = c0[p1] > e30[p1] and c0[p2] > e30[p2] and r[p1] >= 60 and r[p2] >= 60 and dip(p1) and dip(p2)
            row = dict(sym=sym, d=D[c2], rsi2=r[p2], near=c0[c2] >= 0.95 * hi50[c2], steep=bool(base_st and e30u[c2] >= 0.06),
                       steep10=bool(base_st and e30u[c2] >= 0.10), steepP=bool(steepP[p2] and r[p1] >= 60 and r[p2] >= 60))
            for hh in (5, 10, 20):
                if c2 + hh < n:
                    row[f"r{hh}"] = c0[c2 + hh] / c0[c2] - 1; row[f"x{hh}"] = row[f"r{hh}"] - (nb[c2 + hh] / nb[c2] - 1)
            S.append(row)
            if c2 >= n - 3 and row["steepP"]:
                PR.append((sym, x.iloc[-130:]))
            if c2 >= n - 3:
                NOW.append(("PRICE-STEEP " if row["steepP"] else "STEEP " if row["steep"] else "") + f"{sym} ({D[c2]:%d %b}, lows {c0[p1]:.1f} -> {c0[p2]:.1f}, RSI {r[p1]:.0f} -> {r[p2]:.0f})")
            stop = l0[p2]
            for mode in ("2R", "trail"):
                t = SP.sim(o0, h0, l0, c0, c2, h0[c2] * 1.001, stop, mode, below10 if mode == "trail" else None, hold=15 if mode == "2R" else 60)
                if t:
                    j0, k2, e, px, st = t
                    TR.append(dict(sym=sym, d=D[j0], ex=mode, R=((px - e) / (e - st)) - COST * e / (e - st), pct=px / e - 1 - COST,
                                   rsi2=row["rsi2"], near=row["near"], steep=row["steep"], steep10=row["steep10"], steepP=row["steepP"]))
        # baseline for steep: any day in the same steep trend (EMA30 up >= 6%, close above it, RSI >= 60)
        for k in range(221, n - 20, 3):
            if UP[k] and e30u[k] >= 0.06 and c0[k] > e30[k] and r[k] >= 60:
                BASE.append(dict(d=D[k], r5=c0[k + 5] / c0[k] - 1, r10=c0[k + 10] / c0[k] - 1, r20=c0[k + 20] / c0[k] - 1, steep=True))
            if UP[k] and steepP[k] and r[k] >= 60:
                BASE.append(dict(d=D[k], r5=c0[k + 5] / c0[k] - 1, r10=c0[k + 10] / c0[k] - 1, r20=c0[k + 20] / c0[k] - 1, steepP=True))
    S = pd.DataFrame(S); B = pd.DataFrame(BASE); T = pd.DataFrame(TR)
    end = max(x.index[-1] for x in P.values())
    per = [(end - pd.DateOffset(years=1), "last 1y"), (pd.Timestamp("2023-01-01"), "2023+"), (pd.Timestamp("2016-01-01"), "2016-26")]
    B["steep"] = B.get("steep", pd.Series(False, index=B.index)).fillna(False).astype(bool)
    B["steepP"] = B.get("steepP", pd.Series(False, index=B.index)).fillna(False).astype(bool)
    for a, lab in per:
        bp = B[(B.d >= a) & B.steepP]; z = S[(S.d >= a) & S.steepP]
        print(f"R| PRICE-STEEP {lab}: any such day 5d {bp.r5.mean() * 100:+.2f}% 10d {bp.r10.mean() * 100:+.2f}% 20d {bp.r20.mean() * 100:+.2f}% (up {(bp.r20 > 0).mean() * 100:.0f}%) | "
              f"hidden div n {len(z)} 5d {z.r5.mean() * 100:+.2f}% 10d {z.r10.mean() * 100:+.2f}% 20d {z.r20.mean() * 100:+.2f}% (up {(z.r20 > 0).mean() * 100:.0f}%)", flush=True)
        for mode in ("2R", "trail"):
            zt = T[T.ex.eq(mode) & (T.d >= a) & T.steepP]
            if len(zt):
                g = zt.R[zt.R > 0].sum(); l_ = -zt.R[zt.R < 0].sum()
                print(f"R|   PRICE-STEEP trade {mode:5} n {len(zt):4} won {(zt.R > 0).mean() * 100:3.0f}% avg {zt.R.mean():+.2f}R ({zt.pct.mean() * 100:+.2f}%) PF {g / l_ if l_ else 9:.2f}", flush=True)
        bs = B[(B.d >= a) & B.steep]
        print(f"R| baseline any STEEP-trend day {lab}: 5d {bs.r5.mean() * 100:+.2f}% 10d {bs.r10.mean() * 100:+.2f}% 20d {bs.r20.mean() * 100:+.2f}% (up 20d {(bs.r20 > 0).mean() * 100:.0f}%)", flush=True)
        for nm, m in (("STEEP (EMA30 +6%/20d)", (S.d >= a) & S.steep), ("STEEP10 (EMA30 +10%)", (S.d >= a) & S.steep10)):
            z = S[m]
            if len(z):
                print(f"R|   hidden div {nm:22} n {len(z):5} | 5d {z.r5.mean() * 100:+.2f}% 10d {z.r10.mean() * 100:+.2f}% 20d {z.r20.mean() * 100:+.2f}% "
                      f"(up {(z.r20 > 0).mean() * 100:.0f}%) | vs Nifty 20d {z.x20.mean() * 100:+.2f} beat {(z.x20 > 0).mean() * 100:.0f}%", flush=True)
        for mode in ("2R", "trail"):
            for nm, m in (("STEEP", T.ex.eq(mode) & (T.d >= a) & T.steep), ("STEEP10", T.ex.eq(mode) & (T.d >= a) & T.steep10)):
                z = T[m]
                if len(z):
                    g = z.R[z.R > 0].sum(); l_ = -z.R[z.R < 0].sum()
                    print(f"R|   trade {mode:5} {nm:8} n {len(z):5} won {(z.R > 0).mean() * 100:3.0f}% avg {z.R.mean():+.2f}R ({z.pct.mean() * 100:+.2f}%) PF {g / l_ if l_ else 9:.2f}", flush=True)
        B0 = B[~B.steep & ~B.steepP]; b = B0[B0.d >= a]
        print(f"R| baseline any uptrend day {lab}: 5d {b.r5.mean() * 100:+.2f}% 10d {b.r10.mean() * 100:+.2f}% 20d {b.r20.mean() * 100:+.2f}% (up 20d {(b.r20 > 0).mean() * 100:.0f}%)", flush=True)
        for nm, m in (("all", S.d >= a), ("RSI2>=40", (S.d >= a) & (S.rsi2 >= 40)), ("near 50d high", (S.d >= a) & S.near),
                      ("RSI>=40 + near high", (S.d >= a) & (S.rsi2 >= 40) & S.near)):
            z = S[m]
            if not len(z):
                continue
            print(f"R|   hidden div {nm:20} n {len(z):5} | 5d {z.r5.mean() * 100:+.2f}% 10d {z.r10.mean() * 100:+.2f}% 20d {z.r20.mean() * 100:+.2f}% "
                  f"(up {(z.r20 > 0).mean() * 100:.0f}%) | vs Nifty 20d {z.x20.mean() * 100:+.2f} beat {(z.x20 > 0).mean() * 100:.0f}%", flush=True)
        for mode in ("2R", "trail"):
            for nm, m in (("all", T.ex.eq(mode) & (T.d >= a)), ("RSI>=40 + near high", T.ex.eq(mode) & (T.d >= a) & (T.rsi2 >= 40) & T.near)):
                z = T[m]
                if not len(z):
                    continue
                g = z.R[z.R > 0].sum(); l_ = -z.R[z.R < 0].sum()
                print(f"R|   trade {mode:5} {nm:20} n {len(z):5} won {(z.R > 0).mean() * 100:3.0f}% avg {z.R.mean():+.2f}R ({z.pct.mean() * 100:+.2f}%) PF {g / l_ if l_ else 9:.2f}", flush=True)
    for sym, y in PR:
        for t, rr in y.iterrows():
            print(f"R|P,{sym},{t:%Y-%m-%d},{rr.OPEN:.2f},{rr.HIGH:.2f},{rr.LOW:.2f},{rr.CLOSE:.2f}", flush=True)
    print("R| signals at the last bars: " + ("; ".join(NOW) if NOW else "none"), flush=True)


if __name__ == "__main__":
    main()
