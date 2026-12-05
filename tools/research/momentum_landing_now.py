"""5 Dec 2026 (Amritpal: "Show it to me on some last trade charts and some active now"): 20 SMA landings on stocks the Momentum system
holds (ath_confirm_test route 'mom' / variant C, open positions included). Landing = low <= rising 20 SMA x 1.01 after a 4%+ push in the
last 15 bars, close >= SMA x 0.99, close in the upper half. Trade: buy the landing close, sell the 5th close after. Last 60 sessions.
R| list, R|J chart data."""
import json, os, sys, time
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402
import ath_confirm_test as AC  # noqa: E402
AC.KEEP_OPEN = True
nif = yf.download("^NSEI", start="2014-01-01", auto_adjust=True, progress=False)["Close"].squeeze(); nif.index = pd.to_datetime(nif.index).tz_localize(None)
reg = (nif > nif.rolling(200).mean()).to_dict()
tick = list(symbols("NSE").ticker); rows = []; keep = {}
for i0 in range(0, len(tick), 150):
    ch = tick[i0:i0 + 150]; d = None
    for _ in range(3):
        try:
            d = yf.download(ch, start="2005-01-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
        except Exception:  # noqa: BLE001
            time.sleep(15)
    if d is None or d.empty:
        continue
    for t in ch:
        try:
            x = pd.DataFrame({"O": d["Open"][t], "H": d["High"][t], "L": d["Low"][t], "C": d["Close"][t], "V": d["Volume"][t]}).dropna()
        except Exception:  # noqa: BLE001
            continue
        x = x[(x.C > 0) & (x.O > 0)]
        if len(x) < 400:
            continue
        x.index = pd.to_datetime(x.index).tz_localize(None); n = len(x)
        try:
            T = [tt for tt in AC.trades_for(t.replace(".NS", ""), x, reg) if tt["sys"] == "mom" and tt["v"] == "C"]
        except Exception:  # noqa: BLE001
            continue
        if not T:
            continue
        hold = np.zeros(n, bool); ent = {}
        for tt in T:
            a = x.index.searchsorted(tt["d"]); b = x.index.searchsorted(tt["dx"]) if not tt.get("open") else n
            hold[a:b] = True
            for q in range(a, b): ent[q] = (str(tt["d"].date()), tt["e"])
        o, h, l, c, v = (x[k].values.astype(float) for k in "OHLCV")
        s20 = x.C.rolling(20).mean().values; hh15 = x.H.rolling(15).max().values; val = (x.C * x.V).rolling(20).mean().values
        last = -99
        for i in range(max(n - 60, 30), n):
            if not hold[i] or val[i] < 2e8 or not s20[i] > s20[i - 5] or i - last < 5:
                continue
            rng = h[i] - l[i]
            if not (l[i] <= s20[i] * 1.01 and c[i] >= s20[i] * 0.99 and hh15[i - 1] >= s20[i] * 1.04 and rng > 0 and c[i] >= l[i] + 0.5 * rng):
                continue
            last = i; done = i + 5 < n
            rows.append(dict(sym=t.replace(".NS", ""), d=str(x.index[i].date()), i=i, close=round(c[i], 2), s20=round(s20[i], 2), push=round((hh15[i - 1] / s20[i] - 1) * 100, 1),
                             out=round(c[i + 5], 2) if done else None, ret=round((c[i + 5] / c[i] - 1 - AC.COST) * 100, 2) if done else None,
                             now=round((c[-1] / c[i] - 1) * 100, 2), days=n - 1 - i, mom_since=ent.get(i, ("", 0))[0]))
            keep[t.replace(".NS", "")] = x
    print(f"R| loaded {i0 + len(ch)} / {len(tick)}: {len(rows)} landings", flush=True)
R = pd.DataFrame(rows).sort_values("d", ascending=False)
lastd = max(x.index[-1] for x in keep.values()) if keep else None
print(f"R| last session {lastd.date() if lastd is not None else '-'}", flush=True)
for r in R.itertuples():
    print(f"R| {r.sym:12s} landed {r.d} at {r.close} (20 SMA {r.s20}, push {r.push}%) | Momentum holding since {r.mom_since} | "
          + (f"day-5 close {r.out}: {r.ret:+.2f}% after costs" if r.out is not None else f"ACTIVE day {r.days}/5, now {r.now:+.2f}%"), flush=True)
pick = list(R[R.out.isna()].itertuples())[:6] + list(R[R.out.notna()].itertuples())[:8]
for r in pick:
    x = keep[r.sym]; z = x.tail(120); off = len(x) - len(z)
    J = dict(sym=r.sym, land=r.i - off, ret=r.ret, active=r.out is None, mom_since=r.mom_since, t=[str(q.date()) for q in z.index],
             o=z.O.round(2).tolist(), h=z.H.round(2).tolist(), l=z.L.round(2).tolist(), c=z.C.round(2).tolist(), v=z.V.astype(int).tolist(),
             s20=x.C.rolling(20).mean().tail(120).round(2).tolist())
    js = json.dumps(J, separators=(",", ":"))
    for k in range(0, len(js), 3000):
        print("R|J " + js[k:k + 3000], flush=True)
    print("R|J END", flush=True)
