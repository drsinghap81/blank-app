"""Seykota Trend System (TradingView script, 29 Nov 2026 - Amritpal attached the Pine code and its suggested settings).
Script rules: trend = EMA(fast) > EMA(slow). LONG signal = fast crosses above slow AND close > fast EMA AND ADX(14) >= threshold AND
volume >= 1.2 x SMA20(volume); SHORT mirror. Trailing stop (ATR mode): close - ATR(20) x mult, ratcheting while the trend holds
(reset on a trend flip). The script draws no exit; tested exit: the stop from the previous close is touched (fill at the stop, or the
open on a gap), or the EMAs cross back (exit at the next open). Fill at the next open after a signal.
Sizing as the script: risk 1% of equity per trade, units = risk / (entry - stop at the signal) -> equity x (1 + 1% x R). Also 1x notional.
Settings as the script suggests: equities 50/200 x2.5 ADX 20; futures / commodities 15/150 x3.0 ADX 20; crypto 25/100 x2.0 ADX 25.
Variants: full (ADX + volume), no volume filter, no filters. Markets: NSE stocks (long only, 10-slot equal weight, 0.4%), Nifty / Bank
Nifty (both sides; Yahoo index volume is unreliable -> no volume filter), COMEX / NYMEX gold, silver, crude, natural gas (0.06%),
BTC / ETH (Yahoo BTC-USD / ETH-USD, 0.15%). Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ema_band_ath as E  # noqa: E402


def rma(x, n):
    return pd.Series(x).ewm(alpha=1 / n, adjust=False).mean().to_numpy()


def sim(o, h, l, c, v, D, fast, slow, mult, adxth, both, adxf=True, volf=True, cost=0.0005, start=None, val=None, minval=None):
    n = len(c)
    ef = pd.Series(c).ewm(span=fast, adjust=False).mean().to_numpy(); es = pd.Series(c).ewm(span=slow, adjust=False).mean().to_numpy()
    pc = np.r_[c[0], c[:-1]]; tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    atr = rma(tr, 20); atr14 = rma(tr, 14)
    up = h - np.r_[h[0], h[:-1]]; dn = np.r_[l[0], l[:-1]] - l
    pdm = np.where((up > dn) & (up > 0), up, 0.0); mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    pdi = 100 * rma(pdm, 14) / atr14; mdi = 100 * rma(mdm, 14) / atr14
    dx = 100 * abs(pdi - mdi) / np.maximum(pdi + mdi, 1e-9); adx = rma(dx, 14)
    vma = pd.Series(v).rolling(20).mean().to_numpy() if v is not None else None
    trend = np.where(ef > es, 1, -1)
    trail = np.zeros(n)
    for i in range(n):
        raw = c[i] - atr[i] * mult if trend[i] == 1 else c[i] + atr[i] * mult
        if i == 0 or trend[i] != trend[i - 1]:
            trail[i] = raw
        else:
            trail[i] = max(trail[i - 1], raw) if trend[i] == 1 else min(trail[i - 1], raw)
    out = []; pos = 0
    i = max(slow, 30)
    while i < n - 1:
        if start is not None and D[i] < start:
            i += 1; continue
        cu = trend[i] == 1 and trend[i - 1] == -1; cd = trend[i] == -1 and trend[i - 1] == 1
        ok = ((not adxf) or adx[i] >= adxth) and ((not volf) or (vma is not None and v[i] >= 1.2 * vma[i]))
        if val is not None and not val[i] >= minval:
            ok = False
        side = 1 if (cu and c[i] > ef[i] and ok) else (-1 if (both and cd and c[i] < ef[i] and ok) else 0)
        if not side:
            i += 1; continue
        j = i + 1; ent = o[j]; st0 = trail[i]; risk = abs(ent - st0)
        if risk <= 0 or (side > 0 and ent <= st0) or (side < 0 and ent >= st0):
            i += 1; continue
        k = j; px = None
        while k < n:
            stp = trail[k - 1]
            if side > 0 and l[k] <= stp:
                px = min(o[k], stp) if k > j else stp; break
            if side < 0 and h[k] >= stp:
                px = max(o[k], stp) if k > j else stp; break
            if trend[k] != side and k + 1 < n:          # EMAs crossed back at this close -> next open
                k += 1; px = o[k]; break
            k += 1
        if px is None:
            k = n - 1; px = c[-1]
        r1 = side * (px / ent - 1) - cost
        out.append((D[j], side, ent, D[k], r1, (r1 * ent) / risk, val[i] if val is not None else 0))
        i = k
    return out


def report(tag, tr, D, start, hold=None):
    if not tr:
        print(f"R|   {tag}: no trades", flush=True); return
    T = pd.DataFrame(tr, columns=["ed", "side", "entry", "xd", "r1", "R", "val"])
    end = D[-1]
    cells = []
    for lab, a in (("3y", end - pd.DateOffset(years=3)), ("5y", end - pd.DateOffset(years=5)), ("all", start)):
        z = T[T.xd >= a]
        if not len(z):
            continue
        yrs = max(0.5, (end - a).days / 365.25)
        eq = (1 + 0.01 * z.R).cumprod(); eq1 = (1 + z.r1).cumprod()
        cg = (eq.iloc[-1] ** (1 / yrs) - 1) * 100; dd = (eq / eq.cummax() - 1).min() * 100
        cg1 = (eq1.iloc[-1] ** (1 / yrs) - 1) * 100 if eq1.iloc[-1] > 0 else -100; dd1 = (eq1 / eq1.cummax() - 1).min() * 100
        cells.append(f"{lab}: 1%-risk {cg:+.1f}%/yr fall {dd:.0f}% | 1x {cg1:+.1f}%/yr fall {dd1:.0f}% ({len(z)} tr)")
    print(f"R|   {tag}: {len(T)} trades, won {(T.r1 > 0).mean() * 100:.0f}%, avg {T.R.mean():+.2f}R, best {T.R.max():+.1f}R | " + " | ".join(cells)
          + (f" | hold {hold:+.1f}%/yr" if hold is not None else ""), flush=True)


def yh(t, start="2000-01-01"):
    d = yf.download(t, start=start, progress=False, auto_adjust=False)
    d.columns = [x[0] if isinstance(x, tuple) else x for x in d.columns]; d.index = pd.to_datetime(d.index).tz_localize(None)
    d = d[["Open", "High", "Low", "Close", "Volume"]].dropna(); d = d[(d.Low > 0) & (d.High >= d.Low)]
    bad = (d.Open <= 0) | (d.Open > d.High * 1.001) | (d.Open < d.Low * 0.999); d.loc[bad, "Open"] = d.Close.shift(1)[bad]
    return d.dropna()


def single(name, t, sets, cost, volok, start):
    d = yh(t)
    o, h, l, c, v = (d[k].to_numpy(float) for k in ("Open", "High", "Low", "Close", "Volume"))
    s0 = max(start, d.index[0] + pd.Timedelta(days=400))
    b = d.Close[d.index >= s0]; hold = ((b.iloc[-1] / b.iloc[0]) ** (1 / ((d.index[-1] - s0).days / 365.25)) - 1) * 100
    print(f"R| ===== {name} ({t}) daily, trades from {s0:%Y-%m-%d}, cost {cost * 100:.2f}%", flush=True)
    for fast, slow, mult, ax in sets:
        for lab, af, vf in (("full", True, volok), ("no volume", True, False), ("no filters", False, False)):
            if lab == "no volume" and not volok:
                continue
            tr = sim(o, h, l, c, v if volok else None, d.index, fast, slow, mult, ax, True, af, vf, cost, s0)
            report(f"{fast}/{slow} x{mult} ADX{ax} {lab:10} both", tr, d.index, s0, hold)
        tr = sim(o, h, l, c, v if volok else None, d.index, fast, slow, mult, ax, False, True, volok, cost, s0)
        report(f"{fast}/{slow} x{mult} ADX{ax} full       long", tr, d.index, s0)


def stocks():
    data = E.load()
    for lab, af, vf in (("full", True, True), ("no volume", True, False), ("no filters", False, False)):
        rows = []
        for sym, x in data.items():
            o, h, l, c, v = (x[k].to_numpy(float) for k in "OHLCV")
            val = (x.C * x.V).rolling(20).mean().to_numpy()
            for t in sim(o, h, l, c, v, x.index, 50, 200, 2.5, 20, False, af, vf, E.COST, E.START, val, E.MINV):
                rows.append((sym, t[0], t[2], 0.0, t[6], t[3], t[4]))
        T = pd.DataFrame(rows, columns=["sym", "ed", "entry", "near", "val", "xd", "ret"])
        cg, dd, nt = E.portfolio(T.copy())
        print(f"R| ===== NSE stocks ({len(data)}) 50/200 x2.5 ADX20 {lab}, long only: {E.per_trade(T)}", flush=True)
        print(f"R|   10-slot portfolio: CAGR {cg:+.1f}%  worst fall (closed trades) {dd:.1f}%  trades taken {nt}", flush=True)


if __name__ == "__main__":
    S07 = pd.Timestamp("2007-01-01")
    for nm, t in (("Nifty", "^NSEI"), ("Bank Nifty", "^NSEBANK")):
        single(nm, t, [(50, 200, 2.5, 20), (15, 150, 3.0, 20)], 0.0005, False, S07)
    for nm, t in (("Gold", "GC=F"), ("Silver", "SI=F"), ("Crude", "CL=F"), ("Natural gas", "NG=F")):
        single(nm, t, [(15, 150, 3.0, 20)], 0.0006, True, S07)
    for nm, t in (("Bitcoin", "BTC-USD"), ("Ether", "ETH-USD")):
        single(nm, t, [(25, 100, 2.0, 25)], 0.0015, True, pd.Timestamp("2015-01-01"))
    stocks()
