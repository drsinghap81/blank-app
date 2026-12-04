"""5 Dec 2026 (Amritpal: "Test it further when real movement happens in eth mean time slots"): the squeeze setup only when the setup
candle closes in ETH's busy UTC hours (claude/crypto-option-trader-us-window-real-options-test.md: 13-18 UTC busiest, small bump 01 UTC,
weekends ~40% quieter). ETH and BTC, 15m and 5m, exit 'out when 20/200 are 2% apart' and 1:3. near <= 0.20%."""
import os, runpy
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
SLOTS = (("all hours", dict()), ("weekdays only", dict(weekdays=True)), ("13-18 UTC (US session)", dict(hours=set(range(13, 19)))),
         ("13-18 UTC weekdays", dict(hours=set(range(13, 19)), weekdays=True)), ("13-16 UTC (US open)", dict(hours=set(range(13, 17)))),
         ("00-02 UTC (Asia open)", dict(hours={0, 1, 2})), ("quiet hours (19-12 UTC)", dict(hours=set(range(19, 24)) | set(range(0, 13)))))
for sym in ("ETHUSDT", "BTCUSDT"):
    d5 = M["load"](sym, (2020, 1))
    for tf in ("15min", "5min"):
        d = d5 if tf == "5min" else d5.resample(tf).agg(dict(o="first", h="max", l="min", c="last")).dropna()
        for lab, kw in SLOTS:
            for ex, ek in (("out 2% apart", dict(rr=0, wide=0.02)), ("1:3", dict(rr=3))):
                for sl, sk in (("", {}), (" body>=1.5x", dict(surge=1.5))):
                    M["report"](f"{sym} {tf}", d, f"{lab:24s} {ex:12s}{sl}", M["trades"](d, 0.001, 0.002, 0.002, **ek, **kw, **sk))
