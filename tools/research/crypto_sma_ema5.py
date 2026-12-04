"""5 Dec 2026 (Amritpal: "check 5 ema trail method here as we have in option trader and see if adding a vwap confirmation helps").
Exits: '2% apart' (base) | out on the first close beyond the 5 EMA (option trader exit="ema5") | half off at 1R, rest's stop to entry,
then the 5 EMA close (option trader "ema5_half1") | 5 EMA close but only once the trade is 2R up (half=False; trail starts at 2R).
VWAP confirmation: session VWAP from 00:00 UTC; longs only with the setup close above VWAP, shorts below. Taker costs."""
import os, runpy
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
AG = dict(o="first", h="max", l="min", c="last", v="sum")
for sym in ("ETHUSDT", "BTCUSDT"):
    d5 = M["load"](sym, (2020, 1))
    for tf in ("5min", "15min"):
        d = d5 if tf == "5min" else d5.resample(tf).agg(AG).dropna()
        for bl, bk in (("no BB filter     ", {}), ("BB walk+sqz+exp  ", dict(bb="both")), ("BB sqz+expanding ", dict(bb="sqz"))):
            for vl, vk in (("", {}), ("+VWAP ", dict(vwap=True))):
                for el, ek in (("out 2% apart      ", dict(wide=0.02)), ("5 EMA close       ", dict(wide=1.0, ema=True)),
                               ("half@1R+BE, 5 EMA ", dict(wide=1.0, ema=True, part=1, be=True))):
                    M["report"](f"{sym} {tf}", d, f"{bl}{vl:6s}{el}", M["trades"](d, 0.001, 0.002, 0.002, 0, **bk, **vk, **ek))
