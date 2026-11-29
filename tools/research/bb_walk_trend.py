"""Trend gate: buy signals only in an uptrend, sell signals only in a downtrend (30 Nov 2026, Amritpal: "If it's already in downtrend
then only sell activates and if already in uptrend then only buy activated").
Trend definitions (on the same chart, known at the signal candle's close):
  NONE  no gate (both sides, as before)
  T200  close above the 200-candle SMA = up, below = down
  SLOPE close above a RISING 200 SMA (vs 20 candles ago) = up; below a FALLING one = down; otherwise no trade
  CROSS 50 EMA above the 200 SMA = up, below = down
  EMA3  EMAs stacked: 20 EMA > 50 EMA > 200 EMA = up; 20 < 50 < 200 = down; otherwise no trade
  E921  9 EMA above the 21 EMA = up, below = down
Systems:
  BW  band walk (both sides): fresh close outside BB(20, 2), band rising/falling, both next 2 candles touch -> enter at the 3rd candle's
      open; stop = signal candle's low (buy) / high (sell); exit when Supertrend(10, 3) flips against the trade -> next open.
  KAL Kalman 4-hour as live (Q 0.02/0.001 R 200, 2.6 x MAE(100), stop 3 x ATR(100) trailing; an opposite allowed signal reverses).
Markets: BTC, ETH 4-hour (Binance 2020 ->, one position at a time, % a year and worst fall, 0.15% cost); Nifty, Bank Nifty daily
(2007 ->, 0.05%); NSE stocks daily (>= Rs 10 cr/day, 2008 ->, 0.2%, per trade - stock sells need futures). Prints R| lines."""
import os
import sys
from datetime import date

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crypto_systems as CS  # noqa: E402
import ema_band_ath as E  # noqa: E402
import kalman_bands_test as K  # noqa: E402
import scalp_crypto as SC  # noqa: E402

GATES = ("NONE", "T200", "SLOPE", "CROSS", "EMA3", "E921")


def gates(c):
    s = pd.Series(c); s200 = s.rolling(200).mean().to_numpy(); e50 = s.ewm(span=50, adjust=False).mean().to_numpy()
    e20 = s.ewm(span=20, adjust=False).mean().to_numpy(); e200 = s.ewm(span=200, adjust=False).mean().to_numpy()
    e9 = s.ewm(span=9, adjust=False).mean().to_numpy(); e21 = s.ewm(span=21, adjust=False).mean().to_numpy()
    rise = s200 > np.r_[np.full(20, np.nan), s200[:-20]]; fall = s200 < np.r_[np.full(20, np.nan), s200[:-20]]
    ok = ~np.isnan(s200)
    return {"NONE": (np.ones(len(c), bool), np.ones(len(c), bool)),
            "T200": (ok & (c > s200), ok & (c < s200)),
            "SLOPE": (ok & (c > s200) & rise, ok & (c < s200) & fall),
            "CROSS": (ok & (e50 > s200), ok & (e50 < s200)),
            "EMA3": (ok & (e20 > e50) & (e50 > e200), ok & (e20 < e50) & (e50 < e200)),
            "E921": (e9 > e21, e9 < e21)}


def bw(o, h, l, c, gl, gs, one=True, D=None, start=None, val=None):
    n = len(c)
    m = pd.Series(c).rolling(20).mean().to_numpy(); sd = pd.Series(c).rolling(20).std(ddof=0).to_numpy(); up, lo = m + 2 * sd, m - 2 * sd
    red = CS.supertrend_red(h, l, c); out = []; busy = -1
    for i in range(22, n - 3):
        if one and i + 3 <= busy:
            continue
        if start is not None and D[i] < start:
            continue
        if val is not None and not val[i] >= 1e8:
            continue
        side = 0
        if gl[i] and c[i] > up[i] and c[i - 1] <= up[i - 1] and up[i] > up[i - 1] and h[i + 1] >= up[i + 1] and h[i + 2] >= up[i + 2]:
            side = 1
        elif gs[i] and c[i] < lo[i] and c[i - 1] >= lo[i - 1] and lo[i] < lo[i - 1] and l[i + 1] <= lo[i + 1] and l[i + 2] <= lo[i + 2]:
            side = -1
        if not side:
            continue
        j = i + 3; e = o[j]; st = l[i] if side > 0 else h[i]
        if not (e - st) * side > e * 0.001:
            continue
        px = None; k = j
        for k in range(j, n):
            if (side > 0 and l[k] <= st) or (side < 0 and h[k] >= st):
                px = (min(o[k], st) if side > 0 else max(o[k], st)) if k > j else st; break
            if k + 1 >= n:
                break
            if (side > 0 and red[k]) or (side < 0 and not red[k]):
                k += 1; px = o[k]; break
            if not one and k - j > 250:
                px = c[k]; break
        if px is None:
            px = c[k]
        out.append((j, k, side, e, px, (e - st) * side / e)); busy = k
    return out


def kal(o, h, l, c, gl, gs):
    n = len(c); kk = K.kalman(c)
    mae = pd.Series(np.abs(c - kk)).rolling(100).mean().to_numpy(); up = kk + 2.6 * mae; lo = kk - 2.6 * mae
    pc = np.r_[c[0], c[:-1]]; tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    atr = pd.Series(tr).ewm(alpha=1 / 100, adjust=False).mean().to_numpy()
    bull = c > up; bear = c < lo; out = []; pos = 0; ent = 0.0; ej = 0; stp = 0.0
    for i in range(201, n - 1):
        if pos:
            if (pos > 0 and l[i] <= stp) or (pos < 0 and h[i] >= stp):
                out.append((ej, i, pos, ent, min(o[i], stp) if pos > 0 else max(o[i], stp), 0)); pos = 0
            else:
                stp = max(stp, l[i] - 3 * atr[i]) if pos > 0 else min(stp, h[i] + 3 * atr[i])
        sig = 1 if (bull[i] and not bull[i - 1] and gl[i]) else (-1 if (bear[i] and not bear[i - 1] and gs[i]) else 0)
        if not sig or sig == pos:
            continue
        j = i + 1
        if pos:
            out.append((ej, j, pos, ent, o[j], 0)); pos = 0
        pos, ent, ej = sig, o[j], j
        stp = l[i] - 3 * atr[i] if sig > 0 else h[i] + 3 * atr[i]
    if pos:
        out.append((ej, n - 1, pos, ent, c[-1], 0))
    return out


def curve(trades, c, cost):
    n = len(c); eq = np.ones(n); cur = 1.0; last = 0
    for t in sorted(trades):
        j, k, side, e, px = t[:5]
        eq[last:j] = cur; eq[j:k] = cur * (1 + side * (c[j:k] / e - 1))
        cur = cur * (1 + side * (px / e - 1) - cost); last = k
    eq[last:] = cur
    return eq


def pstat(eq, D, a):
    m = D >= a; z = eq[m] / eq[m][0]; yrs = (D[-1] - D[m][0]).days / 365.25
    cg = (z[-1] ** (1 / yrs) - 1) * 100 if z[-1] > 0 else -100
    return f"{cg:+6.1f}%/yr fall {(z / np.maximum.accumulate(z) - 1).min() * 100:6.1f}%"


def crypto():
    for sym, coin in (("BTCUSDT", "BTC"), ("ETHUSDT", "ETH")):
        x = SC.load(sym, "4h", date(2020, 1, 1)); x = x[(x.h >= x.l) & (x.l > 0)]
        o, h, l, c = (x[k].to_numpy(float) for k in "ohlc"); D = x.index; G = gates(c)
        P = [(D[220], "2020-26"), (pd.Timestamp("2023-01-01"), "2023-26"), (pd.Timestamp("2025-01-01"), "2025-26"), (D[-1] - pd.DateOffset(years=1), "last 12m")]
        print(f"R| ===== {coin} 4-hour (one position at a time, 0.15% cost)", flush=True)
        books = [("KAL live " + ("buy only" if coin == "BTC" else "buy+sell"), kal(o, h, l, c, np.ones(len(c), bool), np.full(len(c), coin == "ETH")))]
        for g in GATES:
            gl, gs = G[g]
            books.append((f"KAL both, gate {g}", kal(o, h, l, c, gl, gs)))
        books.append(("BW buy only", bw(o, h, l, c, np.ones(len(c), bool), np.zeros(len(c), bool))))
        for g in GATES:
            gl, gs = G[g]
            books.append((f"BW both, gate {g}", bw(o, h, l, c, gl, gs)))
        for nm, tr in books:
            eq = curve(tr, c, 0.0015)
            r = np.array([t[2] * (t[4] / t[3] - 1) - 0.0015 for t in tr]) if tr else np.zeros(1)
            ns = sum(1 for t in tr if t[2] < 0)
            print(f"R|   {nm:22} | " + " | ".join(f"{lab}: {pstat(eq, D, a)}" for a, lab in P) +
                  f" | {len(tr)} tr ({ns} sells) won {(r > 0).mean() * 100:.0f}%", flush=True)


def per_trade(name, T, cost):
    T = T.copy(); T["net"] = T.side * (T.px / T.e - 1) - cost; T["R"] = T.net / T.risk
    cells = []
    for sd, lab in ((1, "buys"), (-1, "sells"), (0, "all")):
        Z = T if sd == 0 else T[T.side == sd]
        if not len(Z):
            cells.append(f"{lab}: n 0"); continue
        z3 = Z[Z.t >= "2023-01-01"]
        cells.append(f"{lab}: n {len(Z):5} {Z.R.mean():+.2f}R {Z.net.mean() * 100:+.2f}%/tr (2023-26 n {len(z3)} {z3.R.mean() if len(z3) else 0:+.2f}R)")
    print(f"R|   {name:14} | " + " | ".join(cells), flush=True)


def daily():
    for nm, t in (("Bank Nifty", "^NSEBANK"), ("Nifty", "^NSEI")):
        d = yf.download(t, start="2006-01-01", progress=False, auto_adjust=False)
        d.columns = [x[0] if isinstance(x, tuple) else x for x in d.columns]; d = d[["Open", "High", "Low", "Close"]].dropna()
        o, h, l, c = (d[k].to_numpy(float) for k in ("Open", "High", "Low", "Close")); D = d.index; G = gates(c)
        P = [(pd.Timestamp("2007-06-01"), "2007-26"), (pd.Timestamp("2015-01-01"), "2015-26"), (pd.Timestamp("2023-01-01"), "2023-26")]
        print(f"R| ===== {nm} daily (one position at a time, 0.05% cost)", flush=True)
        for g in GATES:
            gl, gs = G[g]; tr = bw(o, h, l, c, gl, gs); eq = curve(tr, c, 0.0005)
            T = pd.DataFrame([(D[t[0]], t[2], t[3], t[4], t[5]) for t in tr], columns=["t", "side", "e", "px", "risk"])
            print(f"R|   gate {g:5} equity | " + " | ".join(f"{lab}: {pstat(eq, D, a)}" for a, lab in P), flush=True)
            per_trade(f"gate {g}", T, 0.0005)
    if os.environ.get("PILOT"):
        return
    data = E.load(); rows = {g: [] for g in GATES}
    for s, x in data.items():
        o, h, l, c = (x[k].to_numpy(float) for k in "OHLC"); D = x.index; G = gates(c)
        val = (x.C * x.V).rolling(20).mean().to_numpy()
        for g in GATES:
            gl, gs = G[g]
            rows[g] += [(D[t[0]], t[2], t[3], t[4], t[5]) for t in bw(o, h, l, c, gl, gs, one=False, D=D, start=pd.Timestamp("2008-01-01"), val=val)]
    print(f"R| ===== NSE stocks daily ({len(data)} loaded, >= Rs 10 cr/day, every signal, 0.2% cost)", flush=True)
    for g in GATES:
        per_trade(f"gate {g}", pd.DataFrame(rows[g], columns=["t", "side", "e", "px", "risk"]), 0.002)


if __name__ == "__main__":
    crypto()
    daily()
