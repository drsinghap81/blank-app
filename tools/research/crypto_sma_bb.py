"""5 Dec 2026 (Amritpal: half off at 1:3 + rest to '2% apart'; "also check if the entry is a bb walk candle after a BB squeeze expansion").
BB(20,2). squeeze = bandwidth in its lowest 20% of the last 480 bars at any time in the last 10 bars; expansion = bandwidth rising on the
setup candle; walk candle = close at/outside the outer band in the trade's direction. Near <= 0.20%, taker. All hours and quiet hours 19-12 UTC."""
import os, runpy
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
Q = set(range(19, 24)) | set(range(0, 13))
for sym in ("ETHUSDT", "BTCUSDT"):
    d5 = M["load"](sym, (2020, 1))
    for tf in ("15min", "5min"):
        d = d5 if tf == "5min" else d5.resample(tf).agg(dict(o="first", h="max", l="min", c="last")).dropna()
        for hl, hk in (("all hrs", {}), ("quiet  ", dict(hours=Q))):
            for bl, bk in (("no BB filter     ", {}), ("BB walk candle   ", dict(bb="walk")), ("BB sqz+expanding ", dict(bb="sqz")), ("BB walk+sqz+exp  ", dict(bb="both"))):
                for el, ek in (("out 2% apart      ", {}), ("half@3R rest 2%   ", dict(part=3)), ("half@3R +BE rest  ", dict(part=3, be=True))):
                    M["report"](f"{sym} {tf}", d, f"{hl} {bl}{el}", M["trades"](d, 0.001, 0.002, 0.002, 0, wide=0.02, **hk, **bk, **ek))
