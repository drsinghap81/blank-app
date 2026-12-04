"""5 Dec 2026 (Amritpal: "Extend it slightly further when price goes from bottom to above 20 sma and comes back to 20 sma").
NSE stocks on the FIRST pullback to a rising 20 SMA after it turned up from a fall:
  turn     the 20 SMA fell 10+ days, then turned up 5-45 sessions ago and has kept rising (no down day of the SMA since)
  push     after the turn the high got >= 3% above the 20 SMA (it really left the average)
  retest   in the last 2 sessions the low came within 1% of the 20 SMA (or dipped under) and the close is no more than 1% under it;
           first retest since the push (no earlier touch after the push high)
Liquid (20-day traded value >= Rs 20 cr). R| list, R|J chart data for the best."""
import json, os, sys, time
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402
tick = list(symbols("NSE").ticker)
if os.environ.get("PILOT"):
    tick = sorted(tick)[:200]
rows = []; keep = {}
for i in range(0, len(tick), 150):
    ch = tick[i:i + 150]; d = None
    for _ in range(3):
        try:
            d = yf.download(ch, period="400d", auto_adjust=True, progress=False, group_by="column", threads=True); break
        except Exception:  # noqa: BLE001
            time.sleep(15)
    if d is None or d.empty:
        continue
    for t in ch:
        try:
            x = pd.DataFrame({"o": d["Open"][t], "h": d["High"][t], "l": d["Low"][t], "c": d["Close"][t], "v": d["Volume"][t]}).dropna()
        except Exception:  # noqa: BLE001
            continue
        x = x[x.c > 0]
        if len(x) < 220 or (x.c * x.v).tail(20).mean() < 2e8:
            continue
        c, h, l = x.c.values, x.h.values, x.l.values; s20 = x.c.rolling(20).mean().values; s200 = x.c.rolling(200).mean().values; n = len(c)
        sl = np.diff(s20, prepend=np.nan)
        # turn day T: sl[T] > 0, sl[T-1] <= 0, and the SMA rose every day since T
        T = None
        for k in range(n - 1, n - 46, -1):
            if sl[k] > 0 and sl[k - 1] <= 0:
                T = k; break
        if T is None or n - 1 - T < 5 or (sl[T:] <= 0).any():
            continue
        fall = 0
        for k in range(T - 1, T - 80, -1):
            if sl[k] < 0: fall += 1
            else: break
        if fall < 10:
            continue
        hi_rel = (h[T:] / s20[T:] - 1)
        if hi_rel.max() < 0.03:
            continue
        P = T + int(hi_rel.argmax())                                  # the push high (furthest above the SMA)
        if P >= n - 2:
            continue
        touch = (l <= s20 * 1.01)
        if touch[P + 1:n - 2].any():                                  # it already retested before - not the first one
            continue
        if not touch[n - 2:].any() or c[-1] < s20[-1] * 0.99:
            continue
        rows.append(dict(sym=t.replace(".NS", ""), turn=str(x.index[T].date()), fall=fall, push=round(hi_rel.max() * 100, 1), push_d=str(x.index[P].date()),
                         close=round(c[-1], 2), vs20=round((c[-1] / s20[-1] - 1) * 100, 1), above200=None if np.isnan(s200[-1]) else round((c[-1] / s200[-1] - 1) * 100, 1),
                         slope=round((s20[-1] / s20[-6] - 1) * 100, 2), val_cr=round((x.c * x.v).tail(20).mean() / 1e7, 0), T=T, P=P))
        keep[t.replace(".NS", "")] = x
    print(f"R| scanned {i + len(ch)} / {len(tick)}, found {len(rows)}", flush=True)
R = pd.DataFrame(rows)
if R.empty:
    print("R| none"); sys.exit()
R["score"] = R.above200.fillna(-50).clip(-20, 30) + R.push.clip(upper=20) + R.slope * 5
R = R.sort_values("score", ascending=False)
print(f"R| last session {max(x.index[-1] for x in keep.values()).date()}", flush=True)
for r in R.itertuples():
    print(f"R| {r.sym:14s} 20 SMA turned up {r.turn} after falling {r.fall}d | pushed {r.push:+.1f}% above it ({r.push_d}) | now {r.vs20:+.1f}% vs 20 SMA, "
          f"SMA +{r.slope}% in 5d | {'above' if (r.above200 or 0) > 0 else 'below'} 200 SMA ({r.above200}%) | Rs {r.val_cr:.0f} cr/day | close {r.close}", flush=True)
for r in list(R.itertuples())[:10]:
    x = keep[r.sym].tail(260); off = len(keep[r.sym]) - len(x)
    J = dict(sym=r.sym, T=r.T - off, P=r.P - off, t=[str(i.date()) for i in x.index], o=x.o.round(2).tolist(), h=x.h.round(2).tolist(), l=x.l.round(2).tolist(),
             c=x.c.round(2).tolist(), v=x.v.astype(int).tolist())
    js = json.dumps(J, separators=(",", ":"))
    for k in range(0, len(js), 3000):
        print("R|J " + js[k:k + 3000], flush=True)
    print("R|J END", flush=True)
