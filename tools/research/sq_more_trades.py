"""10 Dec 2026 (Amritpal: "I think we need to improve 5 min coindcx strategy to get more trades").
ETH 5m squeeze, live rules (crypto_sq.py: flat20 <= 0.10%/30m, 200 <= 0.20%/2h or <= 0.30% with the trade, 20/200 within 0.20%, fresh close
beyond both, BB walk + band-width squeeze (width in its lowest 20% of 480 bars within the last 10 bars, rising), stop at the setup
candle's other end, out at 2% / 6% apart). Each loosening is changed ONE AT A TIME from the live rule, to see which adds trades without
hurting R a year or the worst run:
  band-width quantile 0.3 / 0.4; band-width lookback 960 / 240 bars; squeeze within the last 20 / 36 bars;
  20/200 gap <= 0.30% / 0.40%; 20 SMA flat <= 0.15%; and two combined versions.
Choose on 2020-2023, report 2024-26 and the last 12 months untouched. Binance USDT-M 5m, CoinDCX cost 0.075% a side."""
import os, runpy
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
FEE = 0.00075


def rep(d, lab, T):
    if not len(T):
        print(f"R| {lab}: no trades", flush=True); return
    r = T.R - 2 * FEE / T.riskpct; t = T.t
    yrs = (d.index[-1] - d.index[230]).days / 365.25
    eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
    tr = r[t < "2024-01-01"]; te = r[t >= "2024-01-01"]; rec = r[t >= d.index[-1] - pd.Timedelta(days=365)]
    ytr = max(1e-9, (pd.Timestamp("2024-01-01", tz=t.dt.tz) - d.index[230]).days / 365.25); yte = max(1e-9, (d.index[-1] - pd.Timestamp("2024-01-01", tz=t.dt.tz)).days / 365.25)
    by = r.groupby(t.dt.year).sum()
    print(f"R| {lab} | {len(T) / yrs:.0f}/yr avg {r.mean():+.2f}R | {r.sum() / yrs:+.0f}R/yr worst run {dd:+.0f}R | 2020-23 {len(tr) / ytr:.0f}/yr {tr.sum() / ytr:+.0f}R/yr | "
          f"2024-26 {len(te) / yte:.0f}/yr {te.sum() / yte:+.0f}R/yr | last 12m {len(rec)} tr {rec.sum():+.0f}R | by year {', '.join(f'{y} {v:+.0f}' for y, v in sorted(by.items(), reverse=True))}", flush=True)


BASE = dict(bb="both", f2w=0.003)
V = [("LIVE                         ", {}),
     ("band-width lowest 30%        ", dict(bwq=0.3)),
     ("band-width lowest 40%        ", dict(bwq=0.4)),
     ("band-width over 80 h (960)   ", dict(bwn=960)),
     ("band-width over 20 h (240)   ", dict(bwn=240)),
     ("squeeze within 20 bars       ", dict(sqw=20)),
     ("squeeze within 36 bars       ", dict(sqw=36)),
     ("20/200 gap <= 0.30%          ", dict(G=0.003)),
     ("20/200 gap <= 0.40%          ", dict(G=0.004)),
     ("20 SMA flat <= 0.15%         ", dict(F1=0.0015)),
     ("30% + within 20 bars         ", dict(bwq=0.3, sqw=20)),
     ("30% + 20 bars + gap 0.30%    ", dict(bwq=0.3, sqw=20, G=0.003))]
d = M["load"]("ETHUSDT", (2025, 6) if os.environ.get("PILOT") else (2020, 1))
print(f"R| ETHUSDT 5m: {d.index[0].date()} -> {d.index[-1].date()}", flush=True)
for W in (0.02, 0.06):
    for lab, kw in V:
        kw = dict(BASE, **kw); F1 = kw.pop("F1", 0.001); G = kw.pop("G", 0.002)
        rep(d, f"out {W * 100:.0f}% | {lab}", M["trades"](d, F1, 0.002, G, 0, wide=W, **kw))
