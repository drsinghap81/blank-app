"""MACD (11, 55, 11) daily buy / sell test (29 Nov 2026, Amritpal: "test macd 11,55,11 settings for buy and sell on daily").
MACD = EMA(fast) - EMA(slow) of the close; signal = EMA(sig) of MACD. Buy = MACD crosses above the signal; sell = crosses below.
Fill at the next day's open. Modes: long only (sell = exit) and long + short (always in, reverse on every cross).
Compared with the standard (12, 26, 9).
A. Indices (Yahoo ^NSEI, ^NSEBANK, ^BSESN from 2000; cost 0.05% a round trip, index futures): CAGR, worst fall, trades, win %, by
   period (last 1 / 3 / 5 / 10 years, since 2007), vs holding.
B. NSE stocks (today's list, Yahoo from 2000, trades from 2007, >= Rs 2 cr a day; long only; 0.4% a round trip): per trade and a
   10-slot equal-weight portfolio (first-come, most liquid first). Survivorship bias - compare settings with each other.
Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ema_band_ath as E  # noqa: E402  (stock loader and 10-slot portfolio)

SETS = [(11, 55, 11), (12, 26, 9)]


def cross(c, f, s, g):
    m = c.ewm(span=f, adjust=False).mean() - c.ewm(span=s, adjust=False).mean(); sg = m.ewm(span=g, adjust=False).mean()
    d = (m - sg).to_numpy(); out = np.zeros(len(d), int)
    out[1:][(d[:-1] <= 0) & (d[1:] > 0)] = 1; out[1:][(d[:-1] >= 0) & (d[1:] < 0)] = -1
    return out


def run(o, c, idx, sig, both, cost, start=60):
    pos, ent, ed = 0, 0.0, None; tr = []
    for i in range(start, len(c) - 1):
        s = sig[i]
        if not s:
            continue
        want = s if both else (1 if s > 0 else 0)
        if want == pos:
            continue
        px = o[i + 1]
        if pos:
            tr.append((ed, idx[i + 1], pos * (px / ent - 1) - cost)); pos = 0
        if want:
            pos, ent, ed = want, px, idx[i + 1]
    op = (ed, pos * (c[-1] / ent - 1), pos) if pos else None
    return tr, op


def istats(tr, op, d, a):
    r = pd.Series([t[2] for t in tr], index=pd.to_datetime([t[1] for t in tr]))
    if op:
        r = pd.concat([r, pd.Series([op[1]], index=[d.index[-1]])])
    r = r[r.index >= a]
    if not len(r):
        return None
    eq = (1 + r).cumprod(); dd = (eq / eq.cummax() - 1).min() * 100; yrs = max(0.5, (d.index[-1] - a).days / 365.25)
    bh = d.Close[d.index >= a]
    return dict(n=len(r), win=round((r > 0).mean() * 100), cagr=(eq.iloc[-1] ** (1 / yrs) - 1) * 100, dd=dd,
                bh=((bh.iloc[-1] / bh.iloc[0]) ** (1 / yrs) - 1) * 100, bdd=(bh / bh.cummax() - 1).min() * 100)


def indices():
    for name, t in (("Nifty", "^NSEI"), ("Bank Nifty", "^NSEBANK"), ("Sensex", "^BSESN")):
        d = yf.download(t, start="2000-01-01", progress=False, auto_adjust=False)
        d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]; d.index = pd.to_datetime(d.index).tz_localize(None)
        d = d[["Open", "High", "Low", "Close"]].dropna(); d = d[(d.Low > 0) & (d.High >= d.Low)]
        bad = (d.Open <= 0) | (d.Open > d.High * 1.001) | (d.Open < d.Low * 0.999); d.loc[bad, "Open"] = d.Close.shift(1)[bad]; d = d.dropna()
        end = d.index[-1]
        print(f"R| ===== {name}: {d.index[0]:%Y-%m-%d} -> {end:%Y-%m-%d}", flush=True)
        for f, s, g in SETS:
            sig = cross(d.Close, f, s, g)
            for both in (False, True):
                tr, op = run(d.Open.to_numpy(), d.Close.to_numpy(), d.index, sig, both, 0.0005)
                cells = []
                for lab, a in (("1y", end - pd.DateOffset(years=1)), ("3y", end - pd.DateOffset(years=3)), ("5y", end - pd.DateOffset(years=5)),
                               ("10y", end - pd.DateOffset(years=10)), ("2007+", pd.Timestamp("2007-01-01"))):
                    S = istats(tr, op, d, a)
                    if S:
                        cells.append(f"{lab} {S['cagr']:+.1f}%/yr fall {S['dd']:.0f}% ({S['n']}, {S['win']}% won; hold {S['bh']:+.1f}% fall {S['bdd']:.0f}%)")
                now = f"now {'LONG' if op and op[2] > 0 else 'SHORT' if op else 'flat'}" + (f" since {op[0]:%d %b %Y} {op[1] * 100:+.1f}%" if op else "")
                print(f"R| ({f},{s},{g}) {'long+short' if both else 'long only '}: {now}", flush=True)
                for cl in cells:
                    print(f"R|     {cl}", flush=True)


def stocks():
    data = E.load()
    for f, s, g in SETS:
        rows = []
        for sym, x in data.items():
            val = (x.C * x.V).rolling(20).mean().to_numpy(); sig = cross(x.C, f, s, g)
            o, c, D = x.O.to_numpy(float), x.C.to_numpy(float), x.index
            pos = None
            for i in range(60, len(c) - 1):
                if pos is not None and sig[i] < 0:
                    rows.append((sym, pos[0], pos[1], 0.0, pos[2], D[i + 1], o[i + 1] / pos[1] - 1 - E.COST)); pos = None
                elif pos is None and sig[i] > 0 and D[i] >= E.START and val[i] >= E.MINV:
                    pos = (D[i + 1], o[i + 1], val[i])
        T = pd.DataFrame(rows, columns=["sym", "ed", "entry", "near", "val", "xd", "ret"])
        cg, dd, nt = E.portfolio(T.copy())
        print(f"R| ===== NSE stocks ({len(data)}) MACD ({f},{s},{g}) long only: {E.per_trade(T)}", flush=True)
        print(f"R|   10-slot portfolio: CAGR {cg:+.1f}%  worst fall (closed trades) {dd:.1f}%  trades taken {nt}", flush=True)


if __name__ == "__main__":
    indices()
    stocks()
