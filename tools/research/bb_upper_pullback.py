"""Upper-band close, then buy the pullback to the middle band (3 Dec 2026, Amritpal: "In an uptrend if a candle closes above rising
upper bb don't do anything, buy when it comes to middle bb that's 20 sma, test 1:2 trail" -> "Do a pilot").

Rules (daily, NSE stocks, long only):
  uptrend : close > SMA50 > SMA200 and SMA50 above its value 20 sessions earlier; >= Rs 2 cr/day (20-day average), close >= Rs 50
  signal  : a CLOSE above the upper Bollinger band (20, 2) while the upper band is rising (up[i] > up[i-1]) - nothing is bought here
  entry   : the first later session (within 15) whose low reaches the middle band (SMA20 of the previous session - a resting limit):
            fill at that level, or at the open if it opens below it. Cancelled if a close falls below SMA50 before the fill.
  stop    : A = 1.5 x ATR(14) below the entry | B = the lower band (previous session) - skip if more than 12% away
  exits   : "1:2"        target 2R, else the stop (max 60 sessions)
            "1:2 + BE"   target 2R; stop to breakeven once 1R is reached
            "trail"      no target; stop trails 2 x ATR below the highest close (chandelier), raised only, max 60 sessions
            "half 2R + trail" half at 2R, the rest trails as above
           Stop and target in one candle -> the stop. Entry candle's low under the stop -> stopped that day.
  control : the same entry / stops / exits on ANY uptrend pullback to the middle band (no upper-band close needed first).
Cost 0.2% a round trip. Survivors only (Yahoo). Portfolio Rs 20 L, 1% risk, max 10 positions, <= 20% each (holy_grail.portfolio).
Periods newest first. PILOT env = 150 stocks. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from trend_bt_global import load  # noqa: E402
import holy_grail as HG  # noqa: E402

PILOT = bool(os.environ.get("PILOT"))
COST, MINVAL, WAIT, MAXH = 0.002, 2e7, 15, 60
EXITS = ("1:2", "1:2 + BE", "trail", "half 2R + trail")


def sim(o, h, l, c, atr, j, e, st, mode):
    """-> (exit index, return incl. half exit)"""
    n = len(c); risk = e - st; tg = e + 2 * risk; stop = st; half = None; best = e
    for k in range(j, min(n, j + MAXH)):
        if l[k] <= stop:
            px = stop if k == j else min(o[k], stop)
            r = px / e - 1
            return k, (0.5 * (half / e - 1) + 0.5 * r) if half else r
        if mode in ("1:2", "1:2 + BE") and h[k] >= tg:
            return k, (max(o[k], tg) if k > j else tg) / e - 1
        if mode == "half 2R + trail" and half is None and h[k] >= tg:
            half = max(o[k], tg) if k > j else tg
        if mode == "1:2 + BE" and h[k] >= e + risk:
            stop = max(stop, e)
        if mode in ("trail", "half 2R + trail"):
            best = max(best, c[k]); stop = max(stop, best - 2 * atr[k])
    k = min(n - 1, j + MAXH - 1); r = c[k] / e - 1
    return k, (0.5 * (half / e - 1) + 0.5 * r) if half else r


def trades_for(sym, x, control=False):
    o, h, l, c = (x[k].to_numpy(float) for k in ("OPEN", "HIGH", "LOW", "CLOSE")); val = x.val.to_numpy(float); D = x.index; n = len(c)
    if n < 260:
        return []
    S = pd.Series(c); m = S.rolling(20).mean().to_numpy(); sd = S.rolling(20).std(ddof=0).to_numpy(); up, lo = m + 2 * sd, m - 2 * sd
    s50, s200 = S.rolling(50).mean().to_numpy(), S.rolling(200).mean().to_numpy()
    pc = np.r_[c[0], c[:-1]]; tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    atr = pd.Series(tr).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
    trend = (c > s50) & (s50 > s200) & (s50 > np.r_[np.full(20, np.nan), s50[:-20]]) & (val >= MINVAL) & (c >= 50)
    out = []; i = 220; busy = -1
    while i < n - 1:
        if i <= busy or not trend[i]:
            i += 1; continue
        if control:
            sig = c[i] > m[i] * 1.01                       # any uptrend day above the middle band, then the same pullback
        else:
            sig = c[i] > up[i] and up[i] > up[i - 1]
        if not sig:
            i += 1; continue
        j = None
        for k in range(i + 1, min(n, i + 1 + WAIT)):
            if c[k - 1] < s50[k - 1]:
                break
            if l[k] <= m[k - 1]:
                j = k; break
        if j is None:
            i += 1; continue
        e = min(o[j], m[j - 1])
        for sk, st in (("A 1.5 ATR", e - 1.5 * atr[j - 1]), ("B lower band", lo[j - 1])):
            if not (0.003 * e < e - st <= 0.12 * e):
                continue
            for mode in EXITS:
                k, r = sim(o, h, l, c, atr, j, e, st, mode)
                out.append(dict(sym=sym, side=1, sig=D[i], entry=D[j], exit=D[k], e=e, stop=st, risk=(e - st) / e, ret=r - COST,
                                r_mult=(r - COST) / ((e - st) / e), half=False, days=k - j, adx=0.0, stopk=sk, exitm=mode, open=k == n - 1))
        busy = j; i = j + 1
    return out


def main():
    d, _ = load("NSE")
    if PILOT:
        keep = sorted(d.SYMBOL.unique())[:150]; d = d[d.SYMBOL.isin(keep)]
    d = d.sort_values(["SYMBOL", "Date"])
    nif = yf.download("^NSEI", start="2015-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    nif.index = pd.to_datetime(nif.index).tz_localize(None); bull = nif > nif.rolling(200).mean()
    C = {s: g.set_index("Date").CLOSE.astype(float).to_dict() for s, g in d.groupby("SYMBOL")}
    days = sorted(d.Date[d.Date >= "2016-06-01"].unique())
    print("R| panel", d.SYMBOL.nunique(), "stocks", "PILOT" if PILOT else "", flush=True)
    for ctl in (False, True):
        rows = []
        for s, g in d.groupby("SYMBOL"):
            rows += trades_for(s, g.set_index("Date"), ctl)
        T = pd.DataFrame(rows)
        if not len(T):
            print("R| no trades", ctl); continue
        T = T[T.entry >= "2016-06-01"]; end = T.entry.max(); lab = "CONTROL any pullback" if ctl else "UPPER-BAND CLOSE -> MIDDLE BAND"
        for sk in ("A 1.5 ATR", "B lower band"):
            for mode in EXITS:
                X = T[(T.stopk == sk) & (T.exitm == mode)]
                if not len(X):
                    continue
                per = {f"last {y}y": (len(Z), round(float(Z.r_mult.mean()), 2), int(round((Z.ret > 0).mean() * 100))) for y in (1, 2, 3, 5)
                       for Z in [X[X.entry > end - pd.DateOffset(years=y)]]}
                st = HG.tstats(X)
                msg = f"R| {lab} | stop {sk} | {mode} | trades {st['n']} avgR {st['avgR']} avg {st['avg']}% win {st['win']}% hold {st['hold']}d risk {st['risk']}% | {per}"
                if not ctl or mode in ("1:2", "trail"):
                    rp = HG.report(HG.portfolio(X, C, days), bull)
                    msg += f" | portfolio CAGR {rp['CAGR']} DD {rp['max DD']} 1y {rp['1y']} 2y {rp['2y']} 3y {rp['3y']} 5y {rp['5y']} years {rp['years']}"
                print(msg, flush=True)


if __name__ == "__main__":
    main()
