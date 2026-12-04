"""5 Dec 2026 (Amritpal: swing trade only, "buy at reversal candle high and add after swing high is taken out", hold 4-5 days;
"if first two landings are small the 3rd or 4th will be large").
Daily NSE, liquid (>= Rs 20 cr/day), 2016 ->. A trend starts when the 20 SMA turns up after falling 10+ days; it ends when the 20 SMA falls
3 days in a row. Inside a trend:
  swing high   the highest high since the turn; a pullback = 2+ lower highs after it; pullbacks are numbered 1, 2, 3, 4+ (by swings)
  depth        (swing high - lowest low before the next new high) / swing high
  landing      the pullback's low within 1.5% of the 20 SMA (or under it)
  RB           a bar inside the pullback (2+ lower highs) that closes in the upper half of its range
  entry        next bar only, above the RB high (+0.1%); stop = RB low; one entry per pullback
  add          a second equal lot when price takes out the swing high (+0.1%) while the first lot is open; same stop
  exit         close of day 4 or 5 after the entry (or the stop) | variant: a close below the 20 SMA, max 10 days
Cost 0.4% a round trip per lot. Returns in % per lot (and the add's % on top)."""
import os, sys, time
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402
COST = 0.004
tick = list(symbols("NSE").ticker)
if os.environ.get("PILOT"):
    tick = sorted(tick)[:300]
P = {}
for i in range(0, len(tick), 150):
    ch = tick[i:i + 150]; d = None
    for _ in range(3):
        try:
            d = yf.download(ch, start="2014-06-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
        except Exception:  # noqa: BLE001
            time.sleep(15)
    if d is None or d.empty:
        continue
    for t in ch:
        try:
            x = pd.DataFrame({"o": d["Open"][t], "h": d["High"][t], "l": d["Low"][t], "c": d["Close"][t], "v": d["Volume"][t]}).dropna()
        except Exception:  # noqa: BLE001
            continue
        x = x[(x.c > 0) & (x.o > 0)]
        if len(x) >= 260:
            P[t.replace(".NS", "")] = x
    print(f"R| loaded {i + len(ch)} / {len(tick)}: {len(P)}", flush=True)

TR, PB = [], []
for s, x in P.items():
    o, h, l, c = (x[k].values.astype(float) for k in "ohlc"); n = len(c); idx = x.index
    s20 = x.c.rolling(20).mean().values; s200 = x.c.rolling(200).mean().values; val = (x.c * x.v).rolling(20).mean().values
    sl = np.diff(s20, prepend=np.nan)
    i = 230
    while i < n - 1:
        # find a turn: slope up today, down yesterday, after 10+ down days
        if not (sl[i] > 0 and sl[i - 1] <= 0):
            i += 1; continue
        f = 0
        for k in range(i - 1, i - 80, -1):
            if sl[k] < 0: f += 1
            else: break
        if f < 10:
            i += 1; continue
        T = i; sh = h[T]; shi = T; pbn = 0; lh = 0; inpb = False; pblow = None; land = False; taken = False; depths = []
        # 5 Dec 2026 ("stock was making lower lows / lower highs and turned to make its first high above the previous high"): the last
        # swing high of the fall (a 3-bar pivot high in the 60 bars before the turn); "bos" = price has since traded above it
        lvl = None
        for q in range(T - 4, max(T - 61, 3), -1):
            if h[q] == h[q - 3:q + 4].max():
                lvl = h[q]; break
        bos = None; nb = 0
        k = T + 1; downrun = 0
        while k < n:
            downrun = downrun + 1 if sl[k] < 0 else 0
            if downrun >= 3:
                break
            if bos is None and lvl is not None and h[k] > lvl:
                bos = k
            if h[k] > sh:                                         # new swing high: a running pullback ends
                if inpb:
                    dpt = (sh - pblow) / sh; depths.append(dpt)
                    PB.append(dict(sym=s, d=idx[k], n=pbn, depth=dpt, land=land, prev=list(depths[:-1])))
                sh, shi = h[k], k; inpb = False; lh = 0; taken = False
            else:
                lh = lh + 1 if h[k] < h[k - 1] else lh
                if not inpb and lh >= 2:
                    inpb = True; pbn += 1; pblow = l[k]; land = False; taken = False
                    if bos is not None:
                        nb += 1
                if inpb:
                    pblow = min(pblow, l[k]); land = land or l[k] <= s20[k] * 1.015
                    rng = h[k] - l[k]
                    if (not taken and k + 1 < n and rng > 0 and c[k] >= l[k] + 0.5 * rng and h[k] < h[k - 1] and val[k] >= 2e8):
                        j = k + 1; ent = h[k] * 1.001
                        if h[j] >= ent:
                            taken = True; ent = max(ent, o[j]); stp = l[k]
                            if 0 < (ent - stp) / ent <= 0.10:
                                res = {}
                                for hold in (4, 5, "20sma"):
                                    last = min(n - 1, j + (hold - 1 if hold != "20sma" else 9)); add = None; out = None
                                    for q in range(j, last + 1):
                                        if l[q] <= stp:
                                            px = stp if q == j else min(o[q], stp); out = px; break
                                        if add is None and h[q] >= sh * 1.001 and (q > j or o[j] < sh * 1.001):
                                            add = max(o[q], sh * 1.001)
                                        if hold == "20sma" and q > j and c[q] < s20[q]:
                                            out = c[q]; break
                                    if out is None:
                                        out = c[last]
                                    res[hold] = ((out / ent - 1) - COST, None if add is None else (out / add - 1) - COST)
                                TR.append(dict(sym=s, d=idx[k], n=pbn, bos=bos is not None and bos < k, nb=nb if bos is not None and bos < k else 0, land=land or l[k] <= s20[k] * 1.015, a200=c[k] > s200[k],
                                               depth_now=(sh - l[k]) / sh, prev=list(depths), **{f"r{hk}": v[0] for hk, v in res.items()},
                                               **{f"a{hk}": v[1] for hk, v in res.items()}))
            k += 1
        i = max(k, i + 1)
T = pd.DataFrame(TR); T = T[T.d >= "2016-01-01"]; B = pd.DataFrame(PB); B = B[B.d >= "2016-01-01"]
last = max(x.index[-1] for x in P.values()); yrs = (last - pd.Timestamp("2016-01-01")).days / 365.25
print(f"R| ===== pullback depth by number (all pullbacks in a rising 20 SMA trend, {len(B)})", flush=True)
for k in (1, 2, 3, 4):
    Z = B[B.n == k] if k < 4 else B[B.n >= 4]
    print(f"R|   pullback {k}{'+' if k == 4 else ' '}: {len(Z)} | median depth {Z.depth.median() * 100:.1f}% | 75th pct {Z.depth.quantile(.75) * 100:.1f}% | landed on the 20 SMA {Z.land.mean() * 100:.0f}%", flush=True)
for k in (3, 4):
    Z = B[B.n == k].copy()
    if Z.empty: continue
    med1 = B[B.n == 1].depth.median(); med2 = B[B.n == 2].depth.median()
    small = Z.prev.apply(lambda p: len(p) >= 2 and p[0] < med1 and p[1] < med2)
    print(f"R|   pullback {k}: after SMALL 1st and 2nd (both under their medians) median depth {Z[small].depth.median() * 100:.1f}% ({small.sum()}) "
          f"vs otherwise {Z[~small].depth.median() * 100:.1f}% ({(~small).sum()}) | deeper than 8%: {(Z[small].depth > .08).mean() * 100:.0f}% vs {(Z[~small].depth > .08).mean() * 100:.0f}%", flush=True)
print(f"R| ===== swing trades: buy above the reversal candle high, stop its low ({len(T)} trades, {len(T) / yrs:.0f}/yr)", flush=True)
def line(Z, lab):
    if len(Z) < 20:
        print(f"R|   {lab}: {len(Z)} trades", flush=True); return
    rec = Z[Z.d >= last - pd.Timedelta(days=365)]
    out = f"R|   {lab:38s} {len(Z):5d} ({len(Z) / yrs:4.0f}/yr)"
    for hk in ("4", "5", "20sma"):
        r = Z[f"r{hk}"]; a = Z[f"a{hk}"].dropna()
        out += f" | {hk:>5s}: won {(r > 0).mean() * 100:2.0f}% avg {r.mean() * 100:+.2f}%, add {len(a) / len(Z) * 100:.0f}% of trades avg {a.mean() * 100 if len(a) else 0:+.2f}%"
    out += f" | last 12m ({len(rec)}) 5d avg {rec.r5.mean() * 100 if len(rec) else 0:+.2f}%"
    print(out, flush=True)
line(T, "all")
for k in (1, 2, 3, 4):
    line(T[T.n == k] if k < 4 else T[T.n >= 4], f"pullback {k}{'+' if k == 4 else ''}")
line(T[T.land], "landed on the 20 SMA")
line(T[T.land & T.a200], "landed on 20 SMA + above 200 SMA")
for k in (1, 2, 3, 4):
    Z = T[T.land & T.a200 & ((T.n == k) if k < 4 else (T.n >= 4))]
    line(Z, f"landed + above 200, pullback {k}{'+' if k == 4 else ''}")
print("R| ===== with the trend change: price first took out the last lower high of the fall", flush=True)
line(T[T.bos], "after the break of the last lower high")
line(T[~T.bos], "before it / never broke it")
for k in (1, 2, 3):
    line(T[T.bos & ((T.nb == k) if k < 3 else (T.nb >= 3))], f"after the break, pullback {k}{'+' if k == 3 else ''}")
line(T[T.bos & T.land & T.a200], "after the break + landed + above 200")
for k in (1, 2, 3):
    line(T[T.bos & T.land & T.a200 & ((T.nb == k) if k < 3 else (T.nb >= 3))], f"  break + landed + 200, pullback {k}{'+' if k == 3 else ''}")
med1 = B[B.n == 1].depth.median(); med2 = B[B.n == 2].depth.median()
sm = T.prev.apply(lambda p: len(p) >= 2 and p[0] < med1 and p[1] < med2)
line(T[(T.n >= 3) & sm], "3rd/4th+ after two SMALL pullbacks")
line(T[(T.n >= 3) & sm & (T.depth_now > 0.08)], "  ... and this one already 8%+ deep")
line(T[(T.n >= 3) & ~sm], "3rd/4th+ otherwise")
print("R| by year, landed + above 200 SMA, 5-day exit (sum of % per trade):", flush=True)
Z = T[T.land & T.a200]
print("R|   " + ", ".join(f"{y} {v * 100:+.0f}% ({m})" for (y, v), m in zip(sorted(Z.groupby(Z.d.dt.year).r5.sum().items(), reverse=True),
                                                            [Z[Z.d.dt.year == y].shape[0] for y in sorted(Z.d.dt.year.unique(), reverse=True)])), flush=True)
