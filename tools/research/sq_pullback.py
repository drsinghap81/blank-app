"""5 Dec 2026 (Amritpal: "When 6% apart can we trade a pullback like when bb width again starts decreasing it gets flat and if a green
candle crosses high of the last rest candle and then add when it closes above middle bb that is 20 sma"). ETH (and BTC as a check),
Binance USDT-M 5m from 2021, also on 15m bars. Costs CoinDCX 0.075% a side on every unit.
Trend context : 20 SMA above the 200 SMA by >= G (long) / below by >= G (short); G = 6%, also 4% and 2% (6% is rare on 5m).
Pullback rest : BB(20,2) width has come off its recent high (bar i-1 width <= 90% of the highest width of the 12 bars before) and is
                flattening (|width change over the last 2 bars| <= 5%); the rest candle (bar i-1) is red for a long / green for a short.
Entry         : buy-stop 1 tick above the rest candle's high (sell-stop below its low), valid for the next 3 bars; cancelled if the rest
                candle's low (high) breaks first.  Stop: the rest candle's other end (also tested: lowest low of the last 6 bars).
Add           : one more equal unit at the first close above the 20 SMA (below it for shorts), if the entry was on the far side of it.
Exits         : X1 close beyond the opposite outer band (long: close < lower band); X2 close back below the 20 SMA (after being above
                it); X3 the trend ends (20/200 gap back under G/2). Stops intrabar, exits at the close.
Baseline      : any bar in the same trend context, same stop / add / exit (a random-timing check of the rest-candle trigger).
R = total P&L / first unit's risk. R| lines: avg R, trades/yr, R/yr, worst run, last 12m, by year."""
import os, runpy
import numpy as np, pandas as pd
S = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
FEE = 0.00075


def ind(d):
    c = d.c.values
    s20 = pd.Series(c).rolling(20).mean().values; s200 = pd.Series(c).rolling(200).mean().values
    sd = pd.Series(c).rolling(20).std().values
    up, dn = s20 + 2 * sd, s20 - 2 * sd; bw = 4 * sd / s20
    return s20, s200, up, dn, bw


def run(d, G, xm, stopk="rest", base=False, seed=1):
    o, h, l, c = (d[k].values for k in "ohlc")
    s20, s200, up, dn, bw = ind(d)
    gap = s20 / s200 - 1
    n = len(c); out = []; i = 215; rng = np.random.default_rng(seed)
    bwmax = pd.Series(bw).shift(2).rolling(12).max().values
    while i < n - 2:
        side = 1 if gap[i - 1] >= G else -1 if gap[i - 1] <= -G else 0
        if not side:
            i += 1; continue
        if base:
            if rng.random() > 0.02:
                i += 1; continue
            ent = c[i]; stp = l[i - 5:i + 1].min() if side > 0 else h[i - 5:i + 1].max(); j0 = i + 1
        else:
            r = i - 1
            rest = (c[r] < o[r]) if side > 0 else (c[r] > o[r])
            calm = bw[r] <= 0.9 * bwmax[r] and abs(bw[r] / bw[r - 2] - 1) <= 0.05
            if not (rest and calm):
                i += 1; continue
            trig = h[r] * 1.00001 if side > 0 else l[r] * 0.99999
            stp = (l[r] if side > 0 else h[r]) if stopk == "rest" else (l[r - 5:r + 1].min() if side > 0 else h[r - 5:r + 1].max())
            ent = None
            for k in range(i, min(i + 3, n)):
                if (side > 0 and l[k] <= stp) or (side < 0 and h[k] >= stp):
                    break
                if (side > 0 and h[k] >= trig) or (side < 0 and l[k] <= trig):
                    ent = max(o[k], trig) if side > 0 else min(o[k], trig); j0 = k; break
            if ent is None:
                i += 1; continue
        risk = abs(ent - stp)
        if not (0.001 <= risk / ent <= 0.04):
            i += 1; continue
        units = [ent]; added = side * (ent - s20[j0 - 1]) > 0; was_above = added; res = None
        for j in range(j0, n):
            if (side > 0 and l[j] <= stp) or (side < 0 and h[j] >= stp):
                px = (min(o[j], stp) if side > 0 else max(o[j], stp)) if j > j0 else stp
                res = (j, px); break
            if j == j0 and not base:
                continue
            if not added and side * (c[j] - s20[j]) > 0:
                units.append(c[j]); added = True; was_above = True; continue
            if side * (c[j] - s20[j]) > 0:
                was_above = True
            if (xm == "X1" and ((side > 0 and c[j] < dn[j]) or (side < 0 and c[j] > up[j]))) or \
               (xm == "X2" and was_above and side * (c[j] - s20[j]) < 0) or \
               (xm == "X3" and abs(gap[j]) < G / 2):
                res = (j, c[j]); break
        if res is None:
            break
        j, px = res
        pnl = sum(side * (px - u) - FEE * (u + px) for u in units)
        out.append(dict(t=d.index[i], R=pnl / risk, n=len(units))); i = j + 1
    return pd.DataFrame(out)


def rep(sym, d, lab, T):
    if not len(T):
        print(f"R| {sym} {lab}: no trades", flush=True); return
    r = T.R; yrs = (d.index[-1] - d.index[215]).days / 365.25
    eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
    by = r.groupby(T.t.dt.year).sum(); rec = r[T.t >= d.index[-1] - pd.Timedelta(days=365)]
    print(f"R| {sym} {lab} | {len(T) / yrs:.0f}/yr avg {r.mean():+.2f}R win {(r > 0).mean() * 100:.0f}% adds {(T.n > 1).mean() * 100:.0f}% | {r.sum() / yrs:+.0f}R/yr | "
          f"worst run {dd:+.0f}R | last 12m {rec.sum():+.0f}R | by year {', '.join(f'{y} {v:+.0f}' for y, v in sorted(by.items(), reverse=True))}", flush=True)


for sym in (("ETHUSDT",) if os.environ.get("PILOT") else ("ETHUSDT", "BTCUSDT")):
    d5 = S["load"](sym, (2025, 6) if os.environ.get("PILOT") else (2021, 1))[["o", "h", "l", "c"]]
    for tf, d in (("5m", d5), ("15m", d5.resample("15min").agg(dict(o="first", h="max", l="min", c="last")).dropna())):
        for G in (0.06, 0.04, 0.02):
            for xm in ("X1", "X2", "X3"):
                rep(sym, d, f"{tf} gap>={G * 100:.0f}% {xm} rest-stop", run(d, G, xm))
            rep(sym, d, f"{tf} gap>={G * 100:.0f}% X2 6-bar-low stop", run(d, G, "X2", stopk="low6"))
            rep(sym, d, f"{tf} gap>={G * 100:.0f}% X2 BASELINE any bar", run(d, G, "X2", base=True))
