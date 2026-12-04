"""5 Dec 2026 (Amritpal: "Show me an example setup, the very last one that occurred"): the latest ETH 15-minute squeeze setup with the
backtest rules (flat F1 0.10% / F2 0.20%, near <= 0.20%, fresh close past both SMAs, stop-entry past the candle within 3 bars, stop at the
other end, out when 20/200 are 2% apart). Monthly zips to last month + daily zips for this month. R|J lines = JSON of the last 3 setups."""
import io, json, os, runpy, zipfile, urllib.request
from datetime import date, timedelta
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
sym = "ETHUSDT"; t = date.today()
m0 = (t.month - 3) % 12 or 12; y0 = t.year if t.month > 3 else t.year - 1
d = M["load"](sym, (y0, m0)); extra = []
k = date(t.year, t.month, 1)
while k < t:
    u = f"https://data.binance.vision/data/futures/um/daily/klines/{sym}/5m/{sym}-5m-{k:%Y-%m-%d}.zip"
    try:
        z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(u, timeout=60).read()))
        x = pd.read_csv(z.open(z.namelist()[0]), header=None, usecols=[0, 1, 2, 3, 4]); x = x[pd.to_numeric(x[0], errors="coerce").notna()].astype(float)
        x.columns = ["t", "o", "h", "l", "c"]; x["t"] = pd.to_datetime(x.t, unit="ms"); extra.append(x.set_index("t"))
    except Exception as ex:  # noqa: BLE001
        print(f"R| daily {k} missing ({str(ex)[:40]})", flush=True)
    k += timedelta(days=1)
if extra: d = pd.concat([d] + extra); d = d[~d.index.duplicated()].sort_index()
print(f"R| data to {d.index[-1]} UTC", flush=True)
TF = os.environ.get("TF", "15min"); BB = os.environ.get("BB")     # 5 Dec: TF=5min BB=both -> BB walk candle after a squeeze that is expanding
if TF != "5min": d = d.resample(TF).agg(dict(o="first", h="max", l="min", c="last")).dropna()
sd = d.c.rolling(20).std().values; bw = pd.Series(4 * sd / d.c.rolling(20).mean().values); bwv = bw.values
sq = (bw <= bw.rolling(480).quantile(0.2)).rolling(10).max().fillna(0).values.astype(bool)
a20 = d.c.rolling(20).mean().values; a200 = d.c.rolling(200).mean().values
F1, F2, G, W = 0.001, 0.002, 0.002, 0.02
c, h, l = d.c.values, d.h.values, d.l.values; n = len(c); out = []; i = 230; busy = 0
while i < n:
    if i < busy or not (abs(a200[i] / a200[i - 24] - 1) <= F2 and abs(a20[i] / a20[i - 6] - 1) <= F1 and abs(a20[i] / a200[i] - 1) <= G):
        i += 1; continue
    hi, lo = max(a20[i], a200[i]), min(a20[i], a200[i]); ph, pl = max(a20[i - 1], a200[i - 1]), min(a20[i - 1], a200[i - 1])
    side = "L" if c[i] > hi and not c[i - 1] > ph else "S" if c[i] < lo and not c[i - 1] < pl else None
    if not side:
        i += 1; continue
    if BB:
        up, dn = a20[i] + 2 * sd[i], a20[i] - 2 * sd[i]
        if not (((c[i] >= up) if side == "L" else (c[i] <= dn)) and sq[i] and bwv[i] > bwv[i - 1]):
            i += 1; continue
    ent = h[i] if side == "L" else l[i]; stp = l[i] if side == "L" else h[i]; risk = abs(ent - stp)
    if not (0.001 <= risk / ent <= 0.015):
        if 0: print(f"R| skipped setup {d.index[i]} risk {risk / ent:.2%}", flush=True); i += 1; continue
    j0, st = None, "no fill (expired)"
    for j in range(i + 1, min(i + 4, n)):
        if (side == "L" and l[j] <= stp) or (side == "S" and h[j] >= stp): st = "cancelled (other side broke first)"; break
        if (side == "L" and h[j] >= ent) or (side == "S" and l[j] <= ent): j0 = j; break
    if j0 is None and i + 3 >= n: st = "pending"
    res = px = None; je = None
    if j0 is not None:
        st = "open"
        for j in range(j0, n):
            if (side == "L" and l[j] <= stp) or (side == "S" and h[j] >= stp): res, px, st, je = -1.0, stp, "stopped", j; break
            if j > j0 and abs(a20[j] / a200[j] - 1) >= W: px = c[j]; res = ((px - ent) if side == "L" else (ent - px)) / risk; st, je = "exit 20/200 2% apart", j; break
        if res is None: px = c[-1]; res = ((px - ent) if side == "L" else (ent - px)) / risk; je = n - 1
    out.append(dict(i=i, j0=j0, je=je, side=side, entry=round(ent, 2), stop=round(stp, 2), px=None if px is None else round(px, 2),
                    R=None if res is None else round(res, 2), status=st))
    busy = (je + 1) if je is not None else i + 1; i = busy
for o in out[-6:]:
    print(f"R| setup {d.index[o['i']]} UTC {o['side']} entry {o['entry']} stop {o['stop']} -> {o['status']} R {o['R']}", flush=True)
for o in out[-3:]:
    a, b = max(0, o["i"] - 120), min(n, (o["je"] or o["i"]) + 30)
    J = dict(o, setup=str(d.index[o["i"]]), fill=None if o["j0"] is None else str(d.index[o["j0"]]), exit=None if o["je"] is None else str(d.index[o["je"]]),
             gap=round(abs(a20[o["i"]] / a200[o["i"]] - 1) * 100, 3), start=str(d.index[a]),
             bars=[[str(d.index[q]), round(d.o.iloc[q], 2), round(h[q], 2), round(l[q], 2), round(c[q], 2),
                    None if np.isnan(a20[q]) else round(a20[q], 2), None if np.isnan(a200[q]) else round(a200[q], 2), None if np.isnan(sd[q]) else round(sd[q], 3)] for q in range(a, b)])
    s = json.dumps(J, separators=(",", ":"))
    for k2 in range(0, len(s), 3000): print("R|J " + s[k2:k2 + 3000], flush=True)
    print("R|J END", flush=True)
