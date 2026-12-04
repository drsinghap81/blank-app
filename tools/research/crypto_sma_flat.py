"""5 Dec 2026 (Amritpal: "try to release flat 200 rule ... I told only closeness of 20 and 200 sma"): the live version (ETH 5m, BB walk +
squeeze expanding, candle stop, out at 2% / 6% apart) with the 200 SMA flatness limit F2 and the 20 SMA flatness F1 loosened or removed.
Near <= 0.20% kept. CoinDCX-like cost 0.075% a side. Also ETH 15m (no BB filter) and BTC 5m for comparison."""
import os, runpy
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
AG = dict(o="first", h="max", l="min", c="last", v="sum")
def rep(lab, d, T, fee=0.00075):
    yrs = (d.index[-1] - d.index[230]).days / 365.25
    if not len(T):
        print(f"R| {lab}: no trades", flush=True); return
    r = T.R - 2 * fee / T.riskpct; eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
    rec = r[T.t >= d.index[-1] - pd.Timedelta(days=365)]; by = r.groupby(T.t.dt.year).sum()
    print(f"R| {lab} | {len(T)} tr ({len(T) / yrs:.0f}/yr) won {(T.R > 0).mean() * 100:.0f}% | avg {r.mean():+.3f}R | {r.sum() / yrs:+.0f}R/yr | worst run {dd:+.0f}R | "
          f"last 12m {rec.sum():+.0f}R | " + ", ".join(f"{y} {v:+.0f}" for y, v in sorted(by.items(), reverse=True)), flush=True)
NEAR = [float(x) for x in os.environ.get("NEAR", "").split(",") if x]
VAR = (("live: 200 flat 0.20%, 20 flat 0.10%", 0.001, 0.002), ("200 flat 0.30%", 0.001, 0.003), ("200 flat 0.50%", 0.001, 0.005),
       ("200 flat 1.0%", 0.001, 0.01), ("no 200 flat rule", 0.001, 9.0), ("no flat rules at all (near only)", 9.0, 9.0))
for sym in ("ETHUSDT", "BTCUSDT"):
    d5 = M["load"](sym, (2020, 1))
    for tf, kw in (("5min", dict(bb="both")), ("15min", {})):
        if sym == "BTCUSDT" and tf == "15min":
            continue
        d = d5 if tf == "5min" else d5.resample(tf).agg(AG).dropna()
        if NEAR:      # 5 Dec 2026: the closeness limit G instead (flatness as live)
            for G in NEAR:
                for W in (0.02, 0.06):
                    rep(f"{sym} {tf} {'BB ' if kw else ''}near <= {G * 100:.2f}% {'(live)' if G == 0.002 else '':6s} out {W * 100:g}%", d, M["trades"](d, 0.001, 0.002, G, 0, wide=W, **kw))
            continue
        for nm, F1, F2 in VAR:
            for W in (0.02, 0.06):
                rep(f"{sym} {tf} {'BB ' if kw else ''}{nm:34s} out {W * 100:g}%", d, M["trades"](d, F1, F2, 0.002, 0, wide=W, **kw))
