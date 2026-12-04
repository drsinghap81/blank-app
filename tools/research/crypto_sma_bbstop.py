"""5 Dec 2026 (Amritpal: "Check if you move SL to upper or lower BB"). Stop compared: setup candle's other end (base) | the opposite
Bollinger band (20, 2) at the setup, fixed | the opposite band, trailed every bar (only tightens). Exits at 20/200 2%, 4%, 6% apart. Taker."""
import os, runpy
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
AG = dict(o="first", h="max", l="min", c="last", v="sum")
for sym, tf, bb, bl in (("ETHUSDT", "15min", None, "no BB"), ("ETHUSDT", "15min", "sqz", "BB sqz+exp"), ("ETHUSDT", "5min", "both", "BB walk+sqz+exp"),
                        ("BTCUSDT", "15min", None, "no BB"), ("BTCUSDT", "5min", "both", "BB walk+sqz+exp")):
    d5 = M["load"](sym, (2020, 1)); d = d5 if tf == "5min" else d5.resample(tf).agg(AG).dropna()
    for sl, sk in (("candle stop     ", {}), ("opposite band   ", dict(bbstop="band")), ("band, trailed   ", dict(bbstop="trail"))):
        for W in (0.02, 0.04, 0.06):
            M["report"](f"{sym} {tf} {bl}", d, f"{sl}exit {W * 100:g}% apart", M["trades"](d, 0.001, 0.002, 0.002, 0, wide=W, **sk, **({"bb": bb} if bb else {})))
