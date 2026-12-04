"""5 Dec 2026 (Amritpal: "Does a flat 200 sma act as resistance to the price from below and as support if above?").
ETH and BTC, 5m and 15m, Binance 2020 ->. A TOUCH = the bar's high reaches the line while the previous close was below it (from below),
or the low reaches it while the previous close was above (from above). After a touch: which comes first - a 1% move AWAY back the way it
came (the line held: rejected) or 1% THROUGH it (broke)? Also 0.5% and 2%. One touch per 12 bars per line.
Lines: the 200 SMA when flat (|change over 24 bars| <= 0.20%), the 200 SMA when sloping (> 0.5%), and a control line = the flat 200 SMA
shifted 0.7% away (a level with no meaning). If the 200 SMA is real support / resistance, 'held' should beat the control clearly."""
import os, runpy
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
AG = dict(o="first", h="max", l="min", c="last", v="sum")
def run(d, line, mask, mv, look=288):
    h, l, c = d.h.values, d.l.values, d.c.values; n = len(c); held = broke = none = 0; last = -99
    for i in range(201, n - 1):
        if not mask[i] or i - last < 12 or np.isnan(line[i]):
            continue
        L = line[i]
        if c[i - 1] < line[i - 1] and h[i] >= L:      # from below: resistance test
            side = -1
        elif c[i - 1] > line[i - 1] and l[i] <= L:    # from above: support test
            side = 1
        else:
            continue
        last = i; away = L * (1 + side * mv); thru = L * (1 - side * mv); r = None
        for k in range(i + 1, min(n, i + look)):
            if (side < 0 and l[k] <= away) or (side > 0 and h[k] >= away):
                r = "held"; break
            if (side < 0 and h[k] >= thru) or (side > 0 and l[k] <= thru):
                r = "broke"; break
        if r == "held": held += 1
        elif r == "broke": broke += 1
        else: none += 1
    t = held + broke
    return t, (held / t * 100 if t else 0)
for sym in ("ETHUSDT", "BTCUSDT"):
    d5 = M["load"](sym, (2020, 1))
    for tf in ("5min", "15min"):
        d = d5 if tf == "5min" else d5.resample(tf).agg(AG).dropna()
        s200 = d.c.rolling(200).mean().values; ch = np.abs(s200 / np.roll(s200, 24) - 1)
        flat = ch <= 0.002; slope = ch > 0.005; allm = np.ones(len(d), bool)
        for mv in (0.005, 0.01, 0.02):
            out = []
            for nm, line, mask in (("flat 200 SMA", s200, flat), ("sloping 200 SMA", s200, slope), ("control: flat 200 +0.7%", s200 * 1.007, flat),
                                   ("control: flat 200 -0.7%", s200 * 0.993, flat)):
                t, p = run(d, line, mask, mv)
                out.append(f"{nm} {p:.0f}% held ({t})")
            print(f"R| {sym} {tf} move {mv * 100:g}%: " + " | ".join(out), flush=True)
