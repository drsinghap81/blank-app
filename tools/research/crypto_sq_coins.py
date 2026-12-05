"""5 Dec 2026 (Amritpal: "Let's try 1 and 2"): the live ETH squeeze rules on more coins, and the 15-minute quiet-hours version.
Rules = tools/live_server/crypto_sq.py: flat20 <= 0.10%/30m, flat200 <= 0.20%/2h, near <= 0.20%, fresh close beyond both SMAs,
stop-entry past the setup candle (3 bars), stop at its other end, out when the 20/200 are 2% apart.
Versions: 5m + BB walk + squeeze + expanding (= live); 15m quiet hours 19-12 UTC (no BB filter); 15m BB squeeze + expanding.
Costs: CoinDCX 0.075% a side (0.15% round trip), in R per trade. Binance USDT-M 5m klines from 2021 (CoinDCX lists these coins).
R| lines: avg R, trades/yr, R/yr, worst run, last 12m, by year."""
import os, runpy
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
Q = set(range(19, 24)) | set(range(0, 13))
FEE = 0.00075
COINS = ["ETHUSDT", "BTCUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "LTCUSDT", "BCHUSDT", "DOTUSDT", "TRXUSDT", "SUIUSDT"]
if os.environ.get("PILOT"):
    COINS = ["SOLUSDT"]


def rep(sym, d, lab, T):
    if not len(T):
        print(f"R| {sym} {lab}: no trades", flush=True); return
    r = T.R - 2 * FEE / T.riskpct
    yrs = (d.index[-1] - d.index[230]).days / 365.25
    eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
    by = r.groupby(T.t.dt.year).sum(); rec = r[T.t >= d.index[-1] - pd.Timedelta(days=365)]
    print(f"R| {sym} {lab} | {len(T) / yrs:.0f}/yr avg {r.mean():+.2f}R | {r.sum() / yrs:+.0f}R/yr | worst run {dd:+.0f}R | last 12m {rec.sum():+.0f}R ({len(rec)} tr) | "
          f"by year {', '.join(f'{y} {v:+.0f}' for y, v in sorted(by.items(), reverse=True))}", flush=True)


for sym in COINS:
    try:
        d5 = M["load"](sym, (2021, 1))
    except Exception as e:  # noqa: BLE001
        print(f"R| {sym}: no data ({str(e)[:60]})", flush=True); continue
    if len(d5) < 50000:
        print(f"R| {sym}: too little data ({len(d5)} bars)", flush=True); continue
    d15 = d5.resample("15min").agg(dict(o="first", h="max", l="min", c="last")).dropna()
    print(f"R| {sym}: from {d5.index[0].date()}", flush=True)
    rep(sym, d5, "5m  BB walk+sqz+exp (live)  ", M["trades"](d5, 0.001, 0.002, 0.002, 0, wide=0.02, bb="both"))
    rep(sym, d15, "15m quiet hours            ", M["trades"](d15, 0.001, 0.002, 0.002, 0, wide=0.02, hours=Q))
    rep(sym, d15, "15m BB sqz+exp             ", M["trades"](d15, 0.001, 0.002, 0.002, 0, wide=0.02, bb="sqz"))
