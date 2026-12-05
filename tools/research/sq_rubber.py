"""5 Dec 2026 (Amritpal: "From pullback I meant when the trend is near and price will try to go back to mean as 200 sma and 20 sma will
try to come closer ... its like rubber band"). COUNTER-TREND mean reversion after a stretch, ETH and BTC, 5m and 15m, 2021-26,
CoinDCX costs 0.075% a side on every unit.
Stretch    : the 20 SMA is >= G BELOW the 200 SMA (long, snap back up) / >= G ABOVE it (short); G = 6%, 4%, 3%.
Exhaustion : BB(20,2) width has come off its recent high (bar i-1 width <= 90% of the highest of the 12 bars before) and is flattening
             (|change over 2 bars| <= 5%); the rest candle (bar i-1) is still with the stretch (red for a long, green for a short).
Entry      : buy-stop 1 tick above the rest candle's high (sell-stop below its low), valid 3 bars; cancelled if its other end breaks first.
Stop       : the rest candle's other end (also: the extreme of the last 6 bars).
Add        : one more equal unit at the first close above the 20 SMA (below it for shorts).
Exits      : T200 price touches the 200 SMA (filled at the 200 SMA); TG the 20/200 gap shrinks to half; T20 a close back on the wrong
             side of the 20 SMA after being past it (or T200, whichever first). Stops intrabar.
Baseline   : any bar in the same stretch, entry at its close, 6-bar stop, same add / exits.
R = total P&L / first unit's risk. R| lines."""
import os, runpy
import numpy as np, pandas as pd
S = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
FEE = 0.00075


def run(d, G, xm, stopk="rest", base=False, seed=1):
    o, h, l, c = (d[k].values for k in "ohlc")
    cs = pd.Series(c); s20 = cs.rolling(20).mean().values; s200 = cs.rolling(200).mean().values
    sd = cs.rolling(20).std().values; bw = 4 * sd / s20
    bwmax = pd.Series(bw).shift(2).rolling(12).max().values
    gap = s20 / s200 - 1
    n = len(c); out = []; i = 215; rng = np.random.default_rng(seed)
    while i < n - 2:
        side = 1 if gap[i - 1] <= -G else -1 if gap[i - 1] >= G else 0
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
        units = [ent]; added = side * (ent - s20[j0 - 1]) > 0; past = added; res = None
        for j in range(j0, n):
            if (side > 0 and l[j] <= stp) or (side < 0 and h[j] >= stp):
                res = (j, (min(o[j], stp) if side > 0 else max(o[j], stp)) if j > j0 else stp); break
            if (side > 0 and h[j] >= s200[j]) or (side < 0 and l[j] <= s200[j]):
                if xm in ("T200", "T20"):
                    res = (j, max(o[j], s200[j]) if side > 0 else min(o[j], s200[j])); break
            if j == j0 and not base:
                continue
            if not added and side * (c[j] - s20[j]) > 0:
                units.append(c[j]); added = True; past = True; continue
            if side * (c[j] - s20[j]) > 0:
                past = True
            if (xm == "TG" and abs(gap[j]) <= G / 2) or (xm == "T20" and past and side * (c[j] - s20[j]) < 0):
                res = (j, c[j]); break
        if res is None:
            break
        j, px = res
        pnl = sum(side * (px - u) - FEE * (u + px) for u in units)
        out.append(dict(t=d.index[i], R=pnl / risk, n=len(units), side=side)); i = j + 1
    return pd.DataFrame(out)


def rep(sym, d, lab, T):
    if not len(T):
        print(f"R| {sym} {lab}: no trades", flush=True); return
    r = T.R; yrs = (d.index[-1] - d.index[215]).days / 365.25
    eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
    by = r.groupby(T.t.dt.year).sum(); rec = r[T.t >= d.index[-1] - pd.Timedelta(days=365)]
    print(f"R| {sym} {lab} | {len(T) / yrs:.0f}/yr avg {r.mean():+.2f}R win {(r > 0).mean() * 100:.0f}% adds {(T.n > 1).mean() * 100:.0f}% "
          f"longs {r[T.side > 0].sum():+.0f}R shorts {r[T.side < 0].sum():+.0f}R | {r.sum() / yrs:+.0f}R/yr | worst run {dd:+.0f}R | last 12m {rec.sum():+.0f}R | "
          f"by year {', '.join(f'{y} {v:+.0f}' for y, v in sorted(by.items(), reverse=True))}", flush=True)


for sym in (("ETHUSDT",) if os.environ.get("PILOT") else ("ETHUSDT", "BTCUSDT")):
    d5 = S["load"](sym, (2025, 6) if os.environ.get("PILOT") else (2021, 1))[["o", "h", "l", "c"]]
    for tf, d in (("5m", d5), ("15m", d5.resample("15min").agg(dict(o="first", h="max", l="min", c="last")).dropna())):
        for G in (0.06, 0.04, 0.03):
            for xm in ("T200", "TG", "T20"):
                rep(sym, d, f"{tf} stretch>={G * 100:.0f}% exit {xm} rest-stop", run(d, G, xm))
            rep(sym, d, f"{tf} stretch>={G * 100:.0f}% exit T200 6-bar stop", run(d, G, "T200", stopk="low6"))
            rep(sym, d, f"{tf} stretch>={G * 100:.0f}% exit T200 BASELINE any bar", run(d, G, "T200", base=True))
