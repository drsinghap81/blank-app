"""5 Dec 2026 (Amritpal, with a ZYDUSLIFE daily chart: "show me clean daily chart like this where 20 sma turns from falling to rising").
NSE stocks whose 20-day SMA has just turned up (rising for 1-3 sessions after falling for 10+), with the close above it.
Liquid only (20-day average traded value >= Rs 20 cr). R| lines = list; R|J = chart data (last 160 sessions) for the top picks."""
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
        except Exception as e:  # noqa: BLE001
            time.sleep(15)
    if d is None or d.empty:
        continue
    for t in ch:
        try:
            x = pd.DataFrame({"o": d["Open"][t], "h": d["High"][t], "l": d["Low"][t], "c": d["Close"][t], "v": d["Volume"][t]}).dropna()
        except Exception:  # noqa: BLE001
            continue
        x = x[(x.c > 0)]
        if len(x) < 220 or (x.c * x.v).tail(20).mean() < 2e8:
            continue
        s20 = x.c.rolling(20).mean(); s200 = x.c.rolling(200).mean(); sl = s20.diff()
        up = 0
        for k in range(1, 6):
            if sl.iloc[-k] > 0: up += 1
            else: break
        if not (1 <= up <= 3):
            continue
        j = len(x) - 1 - up                                   # last falling day of the 20 SMA
        fall = 0
        for k in range(j, j - 60, -1):
            if sl.iloc[k] < 0: fall += 1
            else: break
        if fall < 10 or x.c.iloc[-1] <= s20.iloc[-1]:
            continue
        drop = (s20.iloc[j] / s20.iloc[j - fall] - 1) * 100
        rows.append(dict(sym=t.replace(".NS", ""), up=up, fall=fall, drop=round(drop, 1), close=round(x.c.iloc[-1], 2),
                         above20=round((x.c.iloc[-1] / s20.iloc[-1] - 1) * 100, 1), above200=None if np.isnan(s200.iloc[-1]) else round((x.c.iloc[-1] / s200.iloc[-1] - 1) * 100, 1),
                         val_cr=round((x.c * x.v).tail(20).mean() / 1e7, 0), turn=str(x.index[-up].date())))
        keep[t.replace(".NS", "")] = x
    print(f"R| scanned {i + len(ch)} / {len(tick)}, found {len(rows)}", flush=True)
R = pd.DataFrame(rows)
if R.empty:
    print("R| none"); sys.exit()
R["score"] = R.fall.clip(upper=30) + R.above200.fillna(-50).clip(-20, 20) / 2
R = R.sort_values("score", ascending=False)
print(f"R| last session {max(x.index[-1] for x in keep.values()).date()}", flush=True)
for r in R.itertuples():
    print(f"R| {r.sym:14s} turned up {r.turn} ({r.up}d) after falling {r.fall}d ({r.drop:+.1f}%) | close {r.close} | {r.above20:+.1f}% above 20 SMA | "
          f"{'above' if (r.above200 or 0) > 0 else 'below'} 200 SMA ({r.above200}%) | Rs {r.val_cr:.0f} cr/day", flush=True)
for s in list(R.sym)[:12]:
    x = keep[s].tail(260)
    J = dict(sym=s, t=[str(i.date()) for i in x.index], o=x.o.round(2).tolist(), h=x.h.round(2).tolist(), l=x.l.round(2).tolist(), c=x.c.round(2).tolist(), v=x.v.astype(int).tolist())
    js = json.dumps(J, separators=(",", ":"))
    for k in range(0, len(js), 3000):
        print("R|J " + js[k:k + 3000], flush=True)
    print("R|J END", flush=True)
