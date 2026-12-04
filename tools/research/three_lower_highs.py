"""5 Dec 2026 (Amritpal, Oliver Velez / Pristine chart: "1) New high 2) 3 lower highs 3) Buy point - RB with bottoming tail"):
setup bar i (all on daily NSE bars, liquid >= Rs 20 cr/day):
  new high  the highest high of the last 20 bars was made 3-8 bars before i
  pullback  3+ lower highs in a row ending at i-1 (each bar's high below the one before) - the bar i may or may not make a lower high
  RB        bar i has a bottoming tail: lower wick >= 50% of its range and close in the upper half of the range
  trend     20 SMA rising (above its value 5 bars ago); variant: also close > 200 SMA; variant: the pullback low at / under the 20 SMA (+1%)
entry     next bar only, stop order 0.1% above bar i's high; stop = bar i's low
exits     2R target | 3R target | close below the 20 SMA (with the stop) - same-bar stop + target = stop. Cost 0.4% a round trip.
Then the CURRENT setups (bar i = the last session): buy above the high next session.
R| lines."""
import json, os, sys, time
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
            d = yf.download(ch, start="2014-01-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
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

def setups(x):
    o, h, l, c = (x[k].values for k in "ohlc"); n = len(c)
    s20 = x.c.rolling(20).mean().values; s200 = x.c.rolling(200).mean().values; val = (x.c * x.v).rolling(20).mean().values
    hh20 = x.h.rolling(20).max().values
    out = []
    for i in range(205, n):
        if val[i] < 2e8 or not s20[i] > s20[i - 5]:
            continue
        rng = h[i] - l[i]
        if rng <= 0 or (min(o[i], c[i]) - l[i]) < 0.5 * rng or c[i] < l[i] + 0.5 * rng:
            continue
        k = i - 1; lh = 0
        while k > 0 and h[k] < h[k - 1]:
            lh += 1; k -= 1
        if lh < 3:
            continue
        top = k                                               # the bar the lower highs started from
        if not (3 <= i - top <= 8) or h[top] < hh20[top] - 1e-9:
            continue
        lowp = l[top:i + 1].min()
        out.append(dict(i=i, a200=c[i] > s200[i], at20=lowp <= s20[i] * 1.01, lh=lh))
    return out

def trade(x, s, mode):
    o, h, l, c = (x[k].values for k in "ohlc"); n = len(c); s20 = x.c.rolling(20).mean().values
    i = s["i"]; j = i + 1
    if j >= n:
        return None
    ent = h[i] * 1.001; stp = l[i]
    if h[j] < ent:
        return None
    ent = max(ent, o[j]); risk = ent - stp
    if risk <= 0 or risk / ent > 0.12:
        return None
    tgt = ent + (2 if mode == "2R" else 3) * risk if mode in ("2R", "3R") else None
    for k in range(j, min(n, j + 120)):
        if l[k] <= stp:
            px = min(o[k], stp) if k > j else stp
            return (px / ent - 1 - COST, (px - ent) / risk, x.index[i], k - j)
        if tgt and h[k] >= tgt:
            return (tgt / ent - 1 - COST, (tgt - ent) / risk, x.index[i], k - j)
        if mode == "20sma" and k > j and c[k] < s20[k]:
            return (c[k] / ent - 1 - COST, (c[k] - ent) / risk, x.index[i], k - j)
    return None

S = {s: setups(x) for s, x in P.items()}
last = max(x.index[-1] for x in P.values())
for flt, nm in ((lambda s: True, "base (rising 20 SMA)"), (lambda s: s["a200"], "+ above 200 SMA"), (lambda s: s["at20"], "+ pullback to the 20 SMA"),
                (lambda s: s["a200"] and s["at20"], "+ above 200 + pullback to 20 SMA")):
    for mode in ("2R", "3R", "20sma"):
        T = []
        for s, L in S.items():
            for z in L:
                if flt(z):
                    r = trade(P[s], z, mode)
                    if r: T.append(r)
        if not T:
            continue
        D = pd.DataFrame(T, columns=["ret", "R", "d", "hold"])
        D = D[D.d >= "2016-01-01"]
        by = D.groupby(D.d.dt.year).R.sum()
        rec = D[D.d >= last - pd.Timedelta(days=365)]
        print(f"R| {nm:36s} exit {mode:5s} | {len(D)} tr ({len(D) / ((last - pd.Timestamp('2016-01-01')).days / 365.25):.0f}/yr) won {(D.ret > 0).mean() * 100:.0f}% "
              f"| avg {D.ret.mean() * 100:+.2f}% {D.R.mean():+.2f}R | hold {D.hold.median():.0f}d | last 12m {len(rec)} tr {rec.R.mean() if len(rec) else 0:+.2f}R | "
              + ", ".join(f"{y} {v:+.0f}R" for y, v in sorted(by.items(), reverse=True)), flush=True)
print(f"R| ===== setups on the last session {last.date()} (buy above the high next session)", flush=True)
cur = []
for s, L in S.items():
    for z in L:
        if P[s].index[z["i"]] == P[s].index[-1] == last:
            x = P[s]; i = z["i"]; s20 = x.c.rolling(20).mean().iloc[i]; s200 = x.c.rolling(200).mean().iloc[i]
            cur.append((s, z, x.h.iloc[i], x.l.iloc[i], s20, s200, x.c.iloc[i]))
for s, z, hi, lo, s20, s200, c in sorted(cur, key=lambda r: (not r[1]["at20"], not r[1]["a200"])):
    print(f"R| {s:14s} buy above {hi * 1.001:,.2f}, stop {lo:,.2f} ({(hi * 1.001 - lo) / (hi * 1.001) * 100:.1f}%) | {z['lh']} lower highs | "
          f"{'at the 20 SMA' if z['at20'] else 'above the 20 SMA'} ({(c / s20 - 1) * 100:+.1f}%) | {'above' if z['a200'] else 'below'} 200 SMA", flush=True)
    x = P[s].tail(130)
    J = dict(sym=s, i=len(x) - 1, t=[str(q.date()) for q in x.index], o=x.o.round(2).tolist(), h=x.h.round(2).tolist(), l=x.l.round(2).tolist(),
             c=x.c.round(2).tolist(), v=x.v.astype(int).tolist(), full_c=P[s].c.tail(330).round(2).tolist())
    js = json.dumps(J, separators=(",", ":"))
    for k in range(0, len(js), 3000):
        print("R|J " + js[k:k + 3000], flush=True)
    print("R|J END", flush=True)
