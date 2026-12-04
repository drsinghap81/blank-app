"""5 Dec 2026 (going live on CoinDCX): the best ETH squeeze version (5m, BB walk+squeeze-expanding, candle stop, out at 2% / 6% apart)
at CoinDCX costs: 0.075% a side (taker 0.059% + slippage, the 0.15% round trip the crypto bots use), and 0.10% a side (pessimistic).
Also the risk-% distribution (sizing) and R by stop width."""
import os, runpy
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
d = M["load"]("ETHUSDT", (2020, 1)); yrs = (d.index[-1] - d.index[230]).days / 365.25
for W in (0.02, 0.06):
    T = M["trades"](d, 0.001, 0.002, 0.002, 0, wide=W, bb="both")
    print(f"R| stop % of price: median {T.riskpct.median() * 100:.2f}%, 10th pct {T.riskpct.quantile(.1) * 100:.2f}%, 90th {T.riskpct.quantile(.9) * 100:.2f}%", flush=True)
    for fee in (0.0005, 0.00075, 0.001):
        r = T.R - 2 * fee / T.riskpct; eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
        rec = r[T.t >= d.index[-1] - pd.Timedelta(days=365)]; by = r.groupby(T.t.dt.year).sum()
        print(f"R| ETH 5m BB out {W * 100:g}% fee {fee * 100:.3f}%/side | {len(T)} tr avg {r.mean():+.3f}R | {r.sum() / yrs:+.0f}R/yr | worst run {dd:+.0f}R | last 12m {rec.sum():+.0f}R | "
              + ", ".join(f"{y} {v:+.0f}" for y, v in sorted(by.items(), reverse=True)), flush=True)
        for lo, hi in ((0.001, 0.002), (0.002, 0.003), (0.003, 0.005), (0.005, 0.04)):
            m = (T.riskpct >= lo) & (T.riskpct < hi)
            print(f"R|    stop {lo * 100:.1f}-{hi * 100:.1f}%: {m.sum()} tr avg {r[m].mean():+.3f}R", flush=True)
