"""Quantitative Breakout Bands (AIBitcoinTrend, TradingView, Kalman filter) - 29 Nov 2026, Amritpal attached the Pine v6 code.
Script logic: 2-state Kalman filter (position, velocity) on the close with Q = [[0.02, 0], [0, 0.001]], R = 200 (measurement noise in
PRICE units, so it behaves differently at different price levels); MAE = SMA100(|close - kalman|); bands = kalman +/- 2.6 x MAE.
Bull trigger = close moves above the upper band (it was not above the bar before); bear = close below the lower band.
Trailing stop: on a trigger, low - 3 x ATR(100); then max(previous stop, low - 3 x ATR(100)) each bar; exit when the low crosses below
it (bear: mirror with the high). Tested: entry at the next open, exit at the stop (or the open on a gap).
Versions: "script" = R = 200 as written; "scaled" = the filter run on price rescaled so the stock's first price is 1,000 (R stays 200),
which keeps the smoothing the same whatever the price level. Modes: long only; long + short (an opposite trigger closes and reverses).
Markets: BTC / ETH (Yahoo, from 2016, 0.15%), Nifty / Bank Nifty, gold / silver (0.05-0.06%), NSE stocks long only (10-slot, 0.4%).
Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ema_band_ath as E  # noqa: E402
import seykota_test as S  # noqa: E402


def kalman(c, qp=0.02, qv=0.001, R=200.0):
    n = len(c); out = np.empty(n)
    xp, xv = c[0], 0.0; p00, p01, p10, p11 = 1.0, 0.0, 0.0, 1.0
    for i in range(n):
        pp = xp + xv; vp = xv
        a00 = p00 + p10; a01 = p01 + p11; a10 = p10; a11 = p11
        q00 = a00 + a01 + qp; q01 = a01; q10 = a10 + a11; q11 = a11 + qv
        y = c[i] - pp; s = q00 + R; k0 = q00 / s; k1 = q10 / s
        xp = pp + k0 * y; xv = vp + k1 * y
        p00 = (1 - k0) * q00; p01 = (1 - k0) * q01; p10 = -k1 * q00 + q10; p11 = -k1 * q01 + q11
        out[i] = xp
    return out


def sim(o, h, l, c, D, both, scaled, cost, start, val=None, minval=None):
    n = len(c)
    base = c[0] / 1000.0 if scaled else 1.0
    k = kalman(c / base) * base
    mae = pd.Series(np.abs(c - k)).rolling(100).mean().to_numpy()
    up = k + 2.6 * mae; lo = k - 2.6 * mae
    pc = np.r_[c[0], c[:-1]]; tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    atr = pd.Series(tr).ewm(alpha=1 / 100, adjust=False).mean().to_numpy()
    bull = c > up; bear = c < lo
    out = []; pos = 0; ent = 0.0; ed = None; stp = 0.0
    for i in range(201, n - 1):
        if pos:                                       # stop check on bar i (stop known from bar i-1)
            if (pos > 0 and l[i] <= stp) or (pos < 0 and h[i] >= stp):
                px = (min(o[i], stp) if pos > 0 else max(o[i], stp))
                out.append((ed, pos, ent, D[i], pos * (px / ent - 1) - cost, val[i] if val is not None else 0)); pos = 0
            else:
                stp = max(stp, l[i] - 3 * atr[i]) if pos > 0 else min(stp, h[i] + 3 * atr[i])
        if D[i] < start or (val is not None and not val[i] >= minval):
            continue
        sig = 1 if (bull[i] and not bull[i - 1]) else (-1 if (both and bear[i] and not bear[i - 1]) else 0)
        if not sig or sig == pos:
            continue
        j = i + 1
        if pos:
            out.append((ed, pos, ent, D[j], pos * (o[j] / ent - 1) - cost, val[i] if val is not None else 0)); pos = 0
        pos, ent, ed = sig, o[j], D[j]
        stp = l[i] - 3 * atr[i] if sig > 0 else h[i] + 3 * atr[i]
    if pos:
        out.append((ed, pos, ent, D[-1], pos * (c[-1] / ent - 1), 0))
    return out


def report(tag, tr, D, start, hold):
    if not tr:
        print(f"R|   {tag}: no trades", flush=True); return
    r = pd.Series([t[4] for t in tr], index=pd.to_datetime([t[3] for t in tr])).sort_index()
    end = D[-1]; cells = []
    for lab, a in (("3y", end - pd.DateOffset(years=3)), ("5y", end - pd.DateOffset(years=5)), ("all", start)):
        z = r[r.index >= a]
        if not len(z):
            continue
        yrs = max(0.5, (end - a).days / 365.25); eq = (1 + z).cumprod()
        cg = (eq.iloc[-1] ** (1 / yrs) - 1) * 100 if eq.iloc[-1] > 0 else -100; dd = (eq / eq.cummax() - 1).min() * 100
        cells.append(f"{lab} {cg:+.1f}%/yr fall {dd:.0f}% ({len(z)})")
    print(f"R|   {tag}: won {(r > 0).mean() * 100:.0f}% avg {r.mean() * 100:+.2f}% | " + " | ".join(cells) + f" | hold {hold:+.1f}%/yr", flush=True)


def single(name, t, cost, start):
    d = S.yh(t)
    o, h, l, c = (d[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))
    s0 = max(start, d.index[0] + pd.Timedelta(days=400))
    b = d.Close[d.index >= s0]; hold = ((b.iloc[-1] / b.iloc[0]) ** (1 / ((d.index[-1] - s0).days / 365.25)) - 1) * 100
    print(f"R| ===== {name} ({t}) daily from {s0:%Y-%m-%d}, cost {cost * 100:.2f}%, price now {c[-1]:,.0f}", flush=True)
    for scaled in (False, True):
        for both in (False, True):
            report(f"{'scaled' if scaled else 'script'} {'long+short' if both else 'long only '}", sim(o, h, l, c, d.index, both, scaled, cost, s0), d.index, s0, hold)


def stocks():
    data = E.load()
    for scaled in (False, True):
        rows = []
        for sym, x in data.items():
            o, h, l, c = (x[k].to_numpy(float) for k in "OHLC")
            val = (x.C * x.V).rolling(20).mean().to_numpy()
            for t in sim(o, h, l, c, x.index, False, scaled, E.COST, E.START, val, E.MINV):
                rows.append((sym, t[0], t[2], 0.0, t[5], t[3], t[4]))
        T = pd.DataFrame(rows, columns=["sym", "ed", "entry", "near", "val", "xd", "ret"])
        cg, dd, nt = E.portfolio(T.copy())
        print(f"R| ===== NSE stocks ({len(data)}) {'scaled' if scaled else 'script'} long only: {E.per_trade(T)}", flush=True)
        print(f"R|   10-slot portfolio: CAGR {cg:+.1f}%  worst fall (closed trades) {dd:.1f}%  trades taken {nt}", flush=True)


if __name__ == "__main__":
    for nm, t, cst, st in (("Bitcoin", "BTC-USD", 0.0015, "2016-01-01"), ("Ether", "ETH-USD", 0.0015, "2016-01-01"),
                           ("Nifty", "^NSEI", 0.0005, "2007-01-01"), ("Bank Nifty", "^NSEBANK", 0.0005, "2007-01-01"),
                           ("Gold", "GC=F", 0.0006, "2007-01-01"), ("Silver", "SI=F", 0.0006, "2007-01-01")):
        single(nm, t, cst, pd.Timestamp(st))
    stocks()
