"""Dump example trades of the ETH 15-minute squeeze ('near <= 0.20%, out when 20/200 are 2% apart') for charts (5 Dec 2026). R|J lines = JSON."""
import json, os, runpy
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
d = M["load"]("ETHUSDT", (2026, 1)).resample("15min").agg(dict(o="first", h="max", l="min", c="last")).dropna()
s20 = d.c.rolling(20).mean(); s200 = d.c.rolling(200).mean()
F1, F2, G, W = 0.0015, 0.003, 0.002, 0.02
c, h, l = d.c.values, d.h.values, d.l.values; a20, a200 = s20.values, s200.values; n = len(c); out = []; i = 230; busy = 0
while i < n - 4:
    if i < busy or not (abs(a200[i] / a200[i - 24] - 1) <= F2 and abs(a20[i] / a20[i - 6] - 1) <= F1 and abs(a20[i] / a200[i] - 1) <= G):
        i += 1; continue
    hi, lo = max(a20[i], a200[i]), min(a20[i], a200[i]); ph, pl = max(a20[i - 1], a200[i - 1]), min(a20[i - 1], a200[i - 1])
    side = "L" if c[i] > hi and not c[i - 1] > ph else "S" if c[i] < lo and not c[i - 1] < pl else None
    if not side:
        i += 1; continue
    ent = h[i] if side == "L" else l[i]; stp = l[i] if side == "L" else h[i]; risk = abs(ent - stp)
    if not (0.001 <= risk / ent <= 0.04):
        i += 1; continue
    j0 = None
    for j in range(i + 1, min(i + 4, n)):
        if (side == "L" and l[j] <= stp) or (side == "S" and h[j] >= stp): break
        if (side == "L" and h[j] >= ent) or (side == "S" and l[j] <= ent): j0 = j; break
    if j0 is None:
        i += 1; continue
    res = None
    for j in range(j0, n):
        if (side == "L" and l[j] <= stp) or (side == "S" and h[j] >= stp): res, px, why = -1.0, stp, "stop"; break
        if j > j0 and abs(a20[j] / a200[j] - 1) >= W: px = c[j]; res = ((px - ent) if side == "L" else (ent - px)) / risk; why = "20/200 2% apart"; break
    if res is None: break
    out.append((i, j0, j, side, ent, stp, px, res, why)); busy = j + 1; i = j + 1
print(f"R| {len(out)} trades in 2026; R: {[round(x[7], 1) for x in out]}", flush=True)
pick = [x for x in out if x[7] > 3][-2:] + [x for x in out if x[7] < 0][-1:]
for (i, j0, j, side, ent, stp, px, res, why) in pick:
    a, b = max(0, i - 80), min(n, j + 20)
    bars = [[int(t.timestamp()), round(r.o, 2), round(r.h, 2), round(r.l, 2), round(r.c, 2), None if np.isnan(x20) else round(x20, 2), None if np.isnan(x200) else round(x200, 2)]
            for t, r, x20, x200 in zip(d.index[a:b], d.iloc[a:b].itertuples(), a20[a:b], a200[a:b])]
    J = dict(side=side, setup=int(d.index[i].timestamp()), fill=int(d.index[j0].timestamp()), exit=int(d.index[j].timestamp()), entry=round(ent, 2), stop=round(stp, 2),
             exit_px=round(px, 2), R=round(res, 2), why=why, bars=bars)
    s = json.dumps(J, separators=(",", ":"))
    for k in range(0, len(s), 3000):
        print("R|J " + s[k:k + 3000], flush=True)
    print("R|J END", flush=True)
