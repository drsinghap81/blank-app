"""17 Dec 2026 (Amritpal: "Implement btc eth supertrend live and paper"): the live bot needs a stop on the exchange, the backtest
(st4h_ema50.py) only exits at 4h opens. This checks the live mechanics on the same data, BTC + ETH, Supertrend(10, 4) both sides
+ daily EMA50:
  - entries only when the wanted state CHANGES (the bot starts flat and stays flat after a stop until the next change);
  - safety stop = the Supertrend line -/+ k x ATR(10) of the closed bar, trailed each bar (only tighter), checked on 4h highs / lows,
    filled at the stop or at the bar's open if it gapped through; k = none / 0 (the line itself) / 0.5 / 1 / 2.
Costs 0.15% a round trip. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import date  # noqa: E402

import scalp_crypto as SC  # noqa: E402

COST = 0.0015


def supertrend(x, m=4.0, n=10):
    h, l, c = x.h.to_numpy(), x.l.to_numpy(), x.c.to_numpy()
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    atr = pd.Series(tr).ewm(alpha=1 / n, adjust=False).mean().to_numpy()
    hl2 = (h + l) / 2; ub = hl2 + m * atr; lb = hl2 - m * atr
    fu, fl = ub.copy(), lb.copy(); d = np.ones(len(c), dtype=int)
    for i in range(1, len(c)):
        fu[i] = ub[i] if (ub[i] < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lb[i] if (lb[i] > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
        if d[i - 1] == -1 and c[i] > fu[i - 1]:
            d[i] = 1
        elif d[i - 1] == 1 and c[i] < fl[i - 1]:
            d[i] = -1
        else:
            d[i] = d[i - 1]
    d[:n] = 0
    line = np.where(d == 1, fl, fu)
    return d, line, atr


def sim(x, want, line, atr, k):
    o, h, l = x.o.to_numpy(), x.h.to_numpy(), x.l.to_numpy(); idx = x.index
    out = []; pos = 0; e = None; stop = None; stops = 0
    for i in range(1, len(x) - 1):
        # bar i+1 opens: act on bar i's close
        j = i + 1
        if pos and want[i] != pos:
            out.append((idx[e], pos * (o[j] / o[e] - 1) - COST)); pos = 0
        if not pos and want[i] != 0 and want[i] != want[i - 1]:
            pos = want[i]; e = j
            stop = None if k is None else (line[i] - pos * k * atr[i])
        elif pos and k is not None:
            ns = line[i] - pos * k * atr[i]
            stop = max(stop, ns) if pos > 0 else min(stop, ns)
        # during bar j: safety stop
        if pos and stop is not None and ((pos > 0 and l[j] <= stop) or (pos < 0 and h[j] >= stop)):
            px = min(o[j], stop) if pos > 0 else max(o[j], stop)
            out.append((idx[e], pos * (px / o[e] - 1) - COST)); pos = 0; stops += 1
    if pos:                                                   # an open trade is marked at the last close
        out.append((idx[e], pos * (x.c.iloc[-1] / o[e] - 1) - COST))
    return pd.DataFrame(out, columns=["entry", "ret"]), stops


def rep(T, a, b):
    Z = T[(T.entry >= a) & (T.entry < b)]
    if not len(Z):
        return "-"
    eq = (1 + Z.ret).cumprod(); yrs = max((b - a).days, 180) / 365.25
    cagr = eq.iloc[-1] ** (1 / yrs) - 1; dd = (eq / eq.cummax().clip(lower=1) - 1).min()
    return f"{len(Z)} tr avg {Z.ret.mean() * 100:+.2f}% CAGR {cagr * 100:+.1f}% DD {dd * 100:.0f}% r/dd {cagr / abs(dd):.2f}"


def main():
    for sym in ("BTCUSDT", "ETHUSDT"):
        x1 = SC.load(sym, "1h", date(2018, 1, 1))
        x = x1.resample("4h", origin="epoch").agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()
        dly = x1.c.resample("1D").last().dropna(); ema = dly.ewm(span=50, adjust=False).mean()
        f = (dly > ema).shift(1).reindex(x.index.normalize()).fillna(False).astype(bool).to_numpy()
        d, line, atr = supertrend(x)
        want = np.where((d == 1) & f, 1, np.where((d == -1) & ~f, -1, 0))
        end = x.index[-1]
        P = {"train 2018-22": (pd.Timestamp("2018-03-01"), pd.Timestamp("2023-01-01")), "test 2023+": (pd.Timestamp("2023-01-01"), end),
             "last 12m": (end - pd.DateOffset(years=1), end)}
        for k in (None, 0.0, 0.5, 1.0, 2.0):
            T, ns = sim(x, want, line, atr, k)
            print(f"R| {sym} safety stop {'none' if k is None else f'line -/+ {k} ATR'} ({ns} stops) | " + " | ".join(f"{p}: {rep(T, a, b)}" for p, (a, b) in P.items()), flush=True)
        r = x.c.iloc[-1]
        print(f"R| {sym} now: close {r:,.2f}, Supertrend {'up' if d[-1] == 1 else 'down'} line {line[-1]:,.2f}, ATR {atr[-1]:,.2f}, "
              f"daily filter {'up' if f[-1] else 'down'}, wanted {want[-1]:+d}", flush=True)


if __name__ == "__main__":
    main()
