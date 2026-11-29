"""Donchian breakout with trend, volume and ATR-buffer filters (29 Nov 2026, Amritpal pasted a TradingView script description:
"Price closes above the highest high of the last 20 candles; price above EMA 200; volume above the 30-period average; breakout exceeds
the level by 0.1 ATR; ATR-based stop: fixed from entry or Chandelier; risk-to-reward > 1:1").
Signal (daily, at the close): close > highest HIGH of the previous 20 bars + 0.1 x ATR(14), close > EMA200, volume > SMA30(volume).
Short (indices only): close < lowest LOW of the previous 20 bars - 0.1 ATR, close < EMA200. Fill at the next open.
Exits (the script leaves the multipliers open; common defaults):
  F2R   fixed stop 2 x ATR(14) below the entry, target 2R (risk:reward 1:2)
  F15R  fixed stop 2 x ATR, target 1.5R
  CH    Chandelier: 3 x ATR(22) below the highest high since entry (trails up), no target
  RAW   plain 20-day breakout (no EMA / volume / ATR buffer filter) with the Chandelier exit - what the filters add
Stops / targets checked from the entry bar on (after its open); a bar touching both = stop first; a gap through = fill at the open.
One trade at a time per symbol. A. NSE stocks long only (today's list, >= Rs 2 cr a day, trades from 2007, 0.4% a round trip, 10-slot
portfolio from ema_band_ath). B. Nifty / Bank Nifty long + short (no volume filter: Yahoo index volume is unreliable), 0.05% cost.
Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ema_band_ath as E  # noqa: E402

MODES = ["F2R", "F15R", "CH", "RAW"]


def atr(h, l, c, n):
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    return pd.Series(tr).ewm(alpha=1 / n, adjust=False).mean().to_numpy()


def sim(o, h, l, c, v, D, mode, both=False, volf=True, start=None, minval=None, val=None, cost=0.004):
    n = len(c)
    a14 = atr(h, l, c, 14); a22 = atr(h, l, c, 22)
    e200 = pd.Series(c).ewm(span=200, adjust=False).mean().to_numpy()
    hh = pd.Series(h).rolling(20).max().shift(1).to_numpy(); ll = pd.Series(l).rolling(20).min().shift(1).to_numpy()
    vma = pd.Series(v).rolling(30).mean().to_numpy() if v is not None else None
    raw = mode == "RAW"; out = []; i = 220
    while i < n - 1:
        if start is not None and D[i] < start:
            i += 1; continue
        side = 0
        if raw:
            if c[i] > hh[i]:
                side = 1
            elif both and c[i] < ll[i]:
                side = -1
        else:
            vok = (not volf) or (vma is not None and v[i] > vma[i])
            if c[i] > hh[i] + 0.1 * a14[i] and c[i] > e200[i] and vok:
                side = 1
            elif both and c[i] < ll[i] - 0.1 * a14[i] and c[i] < e200[i] and vok:
                side = -1
        if not side or (val is not None and not val[i] >= minval):
            i += 1; continue
        j = i + 1; ent = o[j]
        risk = 2 * a14[i]
        stop = ent - side * risk
        tgt = ent + side * risk * (2.0 if mode == "F2R" else 1.5) if mode in ("F2R", "F15R") else None
        ext = h[j] if side > 0 else l[j]
        px = None; k = j
        while k < n:
            if mode in ("CH", "RAW"):
                if k > j:
                    stop = max(stop, ext - 3 * a22[k - 1]) if side > 0 else min(stop, ext + 3 * a22[k - 1])
            if side > 0 and l[k] <= stop:
                px = min(o[k], stop) if k > j else stop; break
            if side < 0 and h[k] >= stop:
                px = max(o[k], stop) if k > j else stop; break
            if tgt is not None and ((side > 0 and h[k] >= tgt) or (side < 0 and l[k] <= tgt)):
                px = (max(o[k], tgt) if side > 0 else min(o[k], tgt)) if k > j else tgt; break
            ext = max(ext, h[k]) if side > 0 else min(ext, l[k])
            k += 1
        if px is None:
            out.append((D[j], side, ent, D[-1], side * (c[-1] / ent - 1), True, val[i] if val is not None else 0)); break
        out.append((D[j], side, ent, D[k], side * (px / ent - 1) - cost, False, val[i] if val is not None else 0))
        i = k
    return out


def indices():
    for name, t in (("Nifty", "^NSEI"), ("Bank Nifty", "^NSEBANK")):
        d = yf.download(t, start="2000-01-01", progress=False, auto_adjust=False)
        d.columns = [x[0] if isinstance(x, tuple) else x for x in d.columns]; d.index = pd.to_datetime(d.index).tz_localize(None)
        d = d[["Open", "High", "Low", "Close"]].dropna(); d = d[(d.Low > 0) & (d.High >= d.Low)]
        bad = (d.Open <= 0) | (d.Open > d.High * 1.001) | (d.Open < d.Low * 0.999); d.loc[bad, "Open"] = d.Close.shift(1)[bad]; d = d.dropna()
        o, h, l, c = (d[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))
        bh = (c[-1] / d.Close[d.index >= "2007-01-01"].iloc[0]) ** (1 / ((d.index[-1] - pd.Timestamp("2007-01-01")).days / 365.25)) - 1
        print(f"R| ===== {name} daily, trades from 2007, cost 0.05%, long + short (hold {bh * 100:+.1f}%/yr)", flush=True)
        for m in MODES:
            for both in (False, True):
                tr = sim(o, h, l, c, None, d.index, m, both=both, volf=False, start=pd.Timestamp("2007-01-01"), cost=0.0005)
                r = pd.Series([t[4] for t in tr], index=pd.to_datetime([t[3] for t in tr]))
                eq = (1 + r).cumprod(); yrs = (d.index[-1] - pd.Timestamp("2007-01-01")).days / 365.25
                cg = (eq.iloc[-1] ** (1 / yrs) - 1) * 100 if len(eq) else 0; dd = (eq / eq.cummax() - 1).min() * 100 if len(eq) else 0
                r3 = r[r.index >= d.index[-1] - pd.DateOffset(years=3)]
                print(f"R|   {m:4} {'long+short' if both else 'long only '}: CAGR {cg:+5.1f}%  worst fall {dd:6.1f}%  trades {len(r):3}  won {(r > 0).mean() * 100:3.0f}%  "
                      f"avg {r.mean() * 100:+.2f}%  last 3y {(np.prod(1 + r3) - 1) * 100:+.1f}% ({len(r3)})", flush=True)


def stocks():
    data = E.load()
    for m in MODES:
        rows = []
        for sym, x in data.items():
            o, h, l, c, v = (x[k].to_numpy(float) for k in "OHLCV")
            val = (x.C * x.V).rolling(20).mean().to_numpy()
            for t in sim(o, h, l, c, v, x.index, m, start=E.START, minval=E.MINV, val=val):
                if not t[5]:
                    rows.append((sym, t[0], t[2], 0.0, t[6], t[3], t[4]))
        T = pd.DataFrame(rows, columns=["sym", "ed", "entry", "near", "val", "xd", "ret"])
        hold = (T.xd - T.ed).dt.days.median() if len(T) else 0
        cg, dd, nt = E.portfolio(T.copy())
        print(f"R| ===== NSE stocks ({len(data)}) {m}: {E.per_trade(T)}  median hold {hold:.0f} days", flush=True)
        print(f"R|   10-slot portfolio: CAGR {cg:+.1f}%  worst fall (closed trades) {dd:.1f}%  trades taken {nt}", flush=True)


if __name__ == "__main__":
    indices()
    stocks()
