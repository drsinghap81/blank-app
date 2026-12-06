"""6 Dec 2026 (Amritpal, reel of the "AMD Po3 Stats" + "Sniper" ribbon indicators on BTC 5m: "Yes check, breakdown from box but ignore
yellow candle"). BTC / ETH USDT-M perpetual, 5m and 15m, Binance klines 2022-01 .. last full month (loader of crypto_sma_squeeze.py).
RIBBON (the Sniper band): EMA 21 vs EMA 55. Bear when EMA21 < EMA55, bull when above.
CANDLE COLOUR: red = a down candle (close < open) in a bear ribbon, green = an up candle in a bull ribbon, YELLOW = any candle against
  the ribbon (an up candle in a bear ribbon / a down candle in a bull one). Yellow candles are ignored: they never trigger an entry and
  never trigger the ribbon exit.
BOX:
  sess  the Asia session box 00:00-07:00 UTC (accumulation); breaks traded 07:00-16:00 UTC (London + New York), one trade a day.
  tight the last N bars (5m: 24 = 2 h, 15m: 16 = 4 h) whose high-low range is <= the 20th percentile of that range over the last 30 days
        (a squeeze box, as the reel's 07:00-09:30 box); one trade a box.
ENTRY: the first non-yellow candle that CLOSES outside the box (red below = short, green above = long), within 12 bars of the box end
  (sess: within the window); fill at the next open. 'any' = the same without the colour rule (for comparison).
EXITS:
  ext  stop = the box's other side, target = box edge +- 1.5 x box height (the indicator's Fib 1.5 extension).
  2R   stop = the breakout candle's other end (its high for a short), target 2R.
  rib  stop = the box's other side, then exit on the first NON-yellow candle closing back across EMA21 (or the ribbon flips); max 1 day.
  Same-bar stop + target = stop. Costs 0.05% a side (0.10% round trip, CoinDCX/Binance taker), in R.
R| lines: trades/yr, win %, avg R, R/yr, worst run, train 2022-23 / test 2024+, last 12 months. PILOT: BTC 5m, 2026 only."""
import os, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from crypto_sma_squeeze import load   # noqa: E402

COST = 0.001
PILOT = bool(os.environ.get("PILOT"))
SYMS = ["BTCUSDT"] if PILOT else ["BTCUSDT", "ETHUSDT"]
START = (2026, 1) if PILOT else (2022, 1)


def run(d, tf, box, colour, exitk):
    o, h, l, c = (d[k].values for k in "ohlc"); n = len(c); idx = d.index
    e21 = d.c.ewm(span=21, adjust=False).mean().values; e55 = d.c.ewm(span=55, adjust=False).mean().values
    bear = e21 < e55
    red = (c < o) & bear; green = (c > o) & ~bear; yellow = ~(red | green)
    hour = idx.hour.values; day = idx.floor("D").values
    out = []
    bars_day = 288 if tf == "5m" else 96
    if box == "tight":
        N = 24 if tf == "5m" else 16
        rng = (d.h.rolling(N).max() - d.l.rolling(N).min()) / d.c
        thr = rng.rolling(30 * bars_day, min_periods=5 * bars_day).quantile(0.2)
        bhi = d.h.rolling(N).max().values; blo = d.l.rolling(N).min().values; ok = (rng <= thr).values
    i = 400; done_day = None
    while i < n - 2:
        if box == "sess":
            if not (7 <= hour[i] < 16) or done_day == day[i]:
                i += 1; continue
            # Asia box of today (bars 00:00-06:59 UTC)
            j0 = np.searchsorted(day, day[i]); j1 = j0 + (7 * bars_day // 24)
            if j1 > i or j1 - j0 < 6:
                i += 1; continue
            hi, lo = h[j0:j1].max(), l[j0:j1].min(); start = i; lim = j0 + (16 * bars_day // 24)
        else:
            if not ok[i]:
                i += 1; continue
            hi, lo = bhi[i], blo[i]; start = i + 1; lim = i + 1 + 12
        k = None; side = None
        for t in range(start, min(lim, n - 2)):
            if c[t] < lo and (red[t] or colour == "any"):
                k, side = t, "S"; break
            if c[t] > hi and (green[t] or colour == "any"):
                k, side = t, "L"; break
            if box == "tight" and (c[t] < lo or c[t] > hi) and colour == "any":
                break
        if k is None:
            if box == "sess":
                done_day = day[i]; i = min(lim, n - 2) if lim > i else i + 1
            else:
                i = start + 12
            continue
        e = o[k + 1]; H = hi - lo
        if side == "S":
            stp = h[k] if exitk == "2R" else hi
            tgt = e - 2 * (stp - e) if exitk == "2R" else lo - 1.5 * H
        else:
            stp = l[k] if exitk == "2R" else lo
            tgt = e + 2 * (e - stp) if exitk == "2R" else hi + 1.5 * H
        risk = (stp - e) if side == "S" else (e - stp)
        if risk <= 0 or risk / e < 0.001 or risk / e > 0.05:
            i = k + 1; done_day = day[i] if box == "sess" else done_day; continue
        R = None; xk = None
        for t in range(k + 1, min(n, k + 1 + bars_day)):
            if (side == "S" and h[t] >= stp) or (side == "L" and l[t] <= stp):
                R = -1.0; xk = t; break
            if exitk != "rib":
                if (side == "S" and l[t] <= tgt) or (side == "L" and h[t] >= tgt):
                    R = abs(tgt - e) / risk; xk = t; break
            else:
                flip = (side == "S" and not bear[t]) or (side == "L" and bear[t])
                back = (side == "S" and c[t] > e21[t] and not yellow[t]) or (side == "L" and c[t] < e21[t] and not yellow[t])
                if (back or flip) and t > k + 1:
                    R = ((e - c[t]) if side == "S" else (c[t] - e)) / risk; xk = t; break
        if R is None:
            xk = min(n - 1, k + bars_day); R = ((e - c[xk]) if side == "S" else (c[xk] - e)) / risk
        R -= COST * e / risk
        out.append((idx[k + 1], side, R, risk / e))
        if box == "sess":
            done_day = day[k]
        i = (xk or k) + 1
    return out


def line(T, lab, end):
    if not T:
        print(f"R| {lab}: no trades", flush=True); return
    D = pd.DataFrame(T, columns=["d", "side", "R", "risk"]).sort_values("d")
    yrs = max(0.25, (D.d.max() - D.d.min()).days / 365.25); r = D.R
    eq = r.cumsum().values; dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
    a = D[D.d < "2024-01-01"].R; b = D[D.d >= "2024-01-01"].R; z = D[D.d >= end - pd.Timedelta(days=365)].R
    sh = D[D.side == "S"].R; lo = D[D.side == "L"].R
    print(f"R| {lab} | {len(D) / yrs:.0f}/yr, risk {D.risk.median() * 100:.2f}% | won {(r > 0).mean() * 100:.0f}% avg {r.mean():+.2f}R {r.sum() / yrs:+.0f}R/yr "
          f"worst run {dd:+.0f}R | train {a.mean() if len(a) else float('nan'):+.2f} / test {b.mean() if len(b) else float('nan'):+.2f}R | 12m {z.sum():+.0f}R ({len(z)}) "
          f"| shorts {sh.mean() if len(sh) else float('nan'):+.2f}R ({len(sh)}) longs {lo.mean() if len(lo) else float('nan'):+.2f}R ({len(lo)})", flush=True)


for sym in SYMS:
    d5 = load(sym, START)
    end = d5.index.max()
    for tf in ("5m", "15m"):
        d = d5 if tf == "5m" else d5.resample("15min").agg(dict(o="first", h="max", l="min", c="last", v="sum")).dropna()
        print(f"R| ===== {sym} {tf}: {d.index.min().date()} -> {end.date()}", flush=True)
        for box in ("sess", "tight"):
            for exitk in ("ext", "2R", "rib"):
                for colour in ("colour", "any"):
                    line(run(d, tf, box, colour, exitk), f"{sym} {tf} {box:5s} {exitk:3s} {'red/green only (yellow ignored)' if colour == 'colour' else 'any candle'}", end)
