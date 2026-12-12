"""12 Dec 2026 (Amritpal "Ok" to testing a stop-size cap on the live ETH squeeze bot, after the 10 Dec short with a 0.50% stop lost
-1.3R on both live books). The 5 Dec test noted tight stops (0.1-0.3%) made all the money and 0.3-0.5% stops lost about -0.66R a
trade, but it was never tested as a rule.
Live rules (crypto_sq.py, from 6 Dec): walk + band-width tests, 200 SMA <= 0.20% (or <= 0.30% when it slopes with the trade).
Rule tested: skip a setup when its stop (setup candle's far end) is more than X% from the entry. X chosen on 2020-2022 only;
2023 -> and the last 12 months reported untouched. Also the size of the effect by stop bucket. Books: out at 2% and 6% apart.
ETH and BTC (BTC as a second instrument, though the bot is ETH-only), Binance USDT-M 5m, CoinDCX costs 0.075% a side.
Approximation: skipped trades are removed from the same trade list (the engine may have taken an overlapping setup instead)."""
import os, runpy
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
FEE = 0.00075
CAPS = [None, 0.0050, 0.0040, 0.0035, 0.0030, 0.0025, 0.0020]


def stats(T, a, b):
    m = (T.t >= a) & (T.t < b); r = T.r[m]
    yrs = max((pd.Timestamp(b) - pd.Timestamp(a)).days / 365.25, 0.1)
    if not len(r):
        return "no trades"
    eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
    return f"{len(r) / yrs:.0f}/yr avg {r.mean():+.2f}R {r.sum() / yrs:+.0f}R/yr worst run {dd:+.0f}R"


for sym in (("ETHUSDT",) if os.environ.get("PILOT") else ("ETHUSDT", "BTCUSDT")):
    d = M["load"](sym, (2025, 1) if os.environ.get("PILOT") else (2020, 1))
    end = d.index[-1]; L12 = end - pd.Timedelta(days=365)
    print(f"R| {sym}: {d.index[0].date()} -> {end.date()}", flush=True)
    for W in (0.02, 0.06):
        T = M["trades"](d, 0.001, 0.002, 0.002, 0, wide=W, bb="both", f2w=0.003).copy()
        T["r"] = T.R - 2 * FEE / T.riskpct
        b = pd.cut(T.riskpct * 100, [0, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.5, 0.7, 5])
        g = T.groupby(b, observed=True).r.agg(["count", "mean"])
        print(f"R| {sym} out {W * 100:.0f}% | by stop size (all years): " + ", ".join(f"{k}: n{int(v['count'])} {v['mean']:+.2f}R" for k, v in g.iterrows()), flush=True)
        for cap in CAPS:
            S = T if cap is None else T[T.riskpct <= cap]
            lab = "live (no cap)" if cap is None else f"stop <= {cap * 100:.2f}%"
            print(f"R| {sym} out {W * 100:.0f}% | {lab:14s} | 2020-22: {stats(S, '2020-01-01', '2023-01-01')} | 2023->: {stats(S, '2023-01-01', end + pd.Timedelta(days=1))} "
                  f"| last 12m: {stats(S, L12, end + pd.Timedelta(days=1))}", flush=True)
