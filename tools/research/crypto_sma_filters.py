"""5 Dec 2026 (Amritpal on a failed long: "200 sma was falling so no buy trade, candle size is small"): the squeeze setup with
(a) trade only with the 200 SMA's 24-bar slope, (b) bigger setup candle (body >= 1.5x / 2x the 50-bar average), (c) both,
on 5m and 15m, BTC and ETH, exits 1:3 and 'out when 20/200 are 2% apart'. near <= 0.20%, flat 0.10% / 0.20%."""
import os, runpy
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
for sym in ("BTCUSDT", "ETHUSDT"):
    d5 = M["load"](sym, (2020, 1))
    for tf in ("5min", "15min"):
        d = d5 if tf == "5min" else d5.resample(tf).agg(dict(o="first", h="max", l="min", c="last")).dropna()
        for lab, kw in (("base", {}), ("with 200 slope", dict(trend=True)), ("body>=1.5x", dict(surge=1.5)), ("body>=2x", dict(surge=2.0)),
                        ("slope + body>=1.5x", dict(trend=True, surge=1.5)), ("slope + body>=2x", dict(trend=True, surge=2.0))):
            for ex, ek in (("1:3", dict(rr=3)), ("out 2% apart", dict(rr=0, wide=0.02))):
                M["report"](f"{sym} {tf}", d, f"{lab:20s} {ex:12s}", M["trades"](d, 0.001, 0.002, 0.002, **ek, **kw))
