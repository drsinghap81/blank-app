"""5 Dec 2026 (Amritpal: "If we run it till a candle closes inside the band"): squeeze setup, exits compared:
'2% apart' (base) | first close back inside the Bollinger band | first close back past the 20 SMA (BB middle) | band exit with the 2%-apart cap
| middle exit with the 2%-apart cap. Entry filters: none / BB walk+squeeze-expanding / squeeze-expanding. Taker costs."""
import os, runpy
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
for sym in ("ETHUSDT", "BTCUSDT"):
    d5 = M["load"](sym, (2020, 1))
    for tf in ("5min", "15min"):
        d = d5 if tf == "5min" else d5.resample(tf).agg(dict(o="first", h="max", l="min", c="last")).dropna()
        for bl, bk in (("no BB filter     ", {}), ("BB walk+sqz+exp  ", dict(bb="both")), ("BB sqz+expanding ", dict(bb="sqz"))):
            for el, ek in (("out 2% apart        ", dict(wide=0.02)), ("close inside band   ", dict(wide=1.0, bbx="band")),
                           ("close past 20 SMA   ", dict(wide=1.0, bbx="mid")), ("band or 2% apart    ", dict(wide=0.02, bbx="band")),
                           ("20 SMA or 2% apart  ", dict(wide=0.02, bbx="mid"))):
                M["report"](f"{sym} {tf}", d, f"{bl}{el}", M["trades"](d, 0.001, 0.002, 0.002, 0, **bk, **ek))
