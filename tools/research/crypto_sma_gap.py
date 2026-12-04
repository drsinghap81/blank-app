"""5 Dec 2026 (Amritpal: "Check on average how much 20 and 200 sma gets apart 2 percent 3 percent etc").
For every filled squeeze setup (near <= 0.20%, flat 0.10%/0.20%, entry past the setup candle within 3 bars):
 - the widest 20/200 gap IN THE TRADE'S DIRECTION over the next 3 days, and before the stop was hit;
 - share of setups that reach 0.5/1/1.5/2/3/4/5%, and the median hours to get there;
then the trade results (taker) with the exit at gap 1% .. 6%."""
import os, runpy
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
AG = dict(o="first", h="max", l="min", c="last", v="sum"); LV = (0.005, 0.01, 0.015, 0.02, 0.03, 0.04, 0.05)
def gaps(d, bb, lab):
    c, h, l = d.c.values, d.h.values, d.l.values; n = len(c); s20 = d.c.rolling(20).mean().values; s200 = d.c.rolling(200).mean().values
    sd = d.c.rolling(20).std().values; bw = pd.Series(4 * sd / s20); bwv = bw.values
    sq = (bw <= bw.rolling(480).quantile(0.2)).rolling(10).max().fillna(0).values.astype(bool)
    hb = int(pd.Timedelta("3D") / (d.index[1] - d.index[0])); bph = pd.Timedelta("1h") / (d.index[1] - d.index[0])
    rows = []; i = 230
    while i < n - hb - 4:
        if not (abs(s200[i] / s200[i - 24] - 1) <= 0.002 and abs(s20[i] / s20[i - 6] - 1) <= 0.001 and abs(s20[i] / s200[i] - 1) <= 0.002):
            i += 1; continue
        hi, lo = max(s20[i], s200[i]), min(s20[i], s200[i]); ph, pl = max(s20[i - 1], s200[i - 1]), min(s20[i - 1], s200[i - 1])
        side = "L" if c[i] > hi and not c[i - 1] > ph else "S" if c[i] < lo and not c[i - 1] < pl else None
        if not side: i += 1; continue
        if bb == "both" and not (((c[i] >= s20[i] + 2 * sd[i]) if side == "L" else (c[i] <= s20[i] - 2 * sd[i])) and sq[i] and bwv[i] > bwv[i - 1]): i += 1; continue
        if bb == "sqz" and not (sq[i] and bwv[i] > bwv[i - 1]): i += 1; continue
        ent = h[i] if side == "L" else l[i]; stp = l[i] if side == "L" else h[i]
        if not (0.001 <= abs(ent - stp) / ent <= 0.04): i += 1; continue
        j0 = None
        for j in range(i + 1, i + 4):
            if (side == "L" and l[j] <= stp) or (side == "S" and h[j] >= stp): break
            if (side == "L" and h[j] >= ent) or (side == "S" and l[j] <= ent): j0 = j; break
        if j0 is None: i += 1; continue
        g = (s20[j0:j0 + hb] / s200[j0:j0 + hb] - 1) * (1 if side == "L" else -1)
        hit = np.where((l[j0:j0 + hb] <= stp) if side == "L" else (h[j0:j0 + hb] >= stp))[0]; ks = hit[0] if len(hit) else hb
        r = dict(gmax=g.max(), gstop=g[:max(ks, 1)].max())
        for v in LV:
            k = np.where(g >= v)[0]; r[f"t{v}"] = k[0] / bph if len(k) else np.nan
        rows.append(r); i = j0 + 12
    D = pd.DataFrame(rows)
    print(f"R| {lab}: {len(D)} filled setups | widest gap in trade direction within 3 days: median {D.gmax.median() * 100:.2f}%, "
          f"average {D.gmax.mean() * 100:.2f}% | before the stop: median {D.gstop.median() * 100:.2f}%, average {D.gstop.mean() * 100:.2f}%", flush=True)
    print(f"R| {lab}:   reached (3 days / before stop / median hours to get there): " + " | ".join(
        f"{v * 100:g}%: {(D.gmax >= v).mean() * 100:.0f}% / {(D.gstop >= v).mean() * 100:.0f}% / {D[f't{v}'].median():.1f}h" for v in LV), flush=True)
for sym, tf, bb, bl in (("ETHUSDT", "15min", None, "no BB"), ("ETHUSDT", "15min", "sqz", "BB sqz+exp"), ("ETHUSDT", "5min", "both", "BB walk+sqz+exp"),
                        ("BTCUSDT", "15min", None, "no BB"), ("BTCUSDT", "5min", "both", "BB walk+sqz+exp")):
    d5 = M["load"](sym, (2020, 1)); d = d5 if tf == "5min" else d5.resample(tf).agg(AG).dropna()
    gaps(d, bb, f"{sym} {tf} {bl}")
    for W in (0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05, 0.06):
        M["report"](f"{sym} {tf} {bl}", d, f"exit at {W * 100:g}% apart", M["trades"](d, 0.001, 0.002, 0.002, 0, wide=W, **({"bb": bb} if bb else {})))
