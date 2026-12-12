"""12 Dec 2026 (Amritpal: "Does this strategy works on 2 mins candles" - the live ETH squeeze bot, 5-minute candles).
Binance USDT-M ETH 1-minute klines -> 2-minute and 5-minute candles (5m rebuilt the same way, as the control).
Live rules (crypto_sma_squeeze.trades: walk + band-width, 200 SMA with the trade <= 0.30%), exits 2% and 6% apart, with and without
the new 0.35% stop cap (live from 12 Dec). On 2-minute candles two versions:
  SAME BARS  every look-back in bars as on the 5m chart (what you'd see applying the rules to a 2-min chart)
  SAME TIME  the band-width look-back scaled to the same clock time (480 -> 1200 bars); the SMA-slope checks stay in bars (engine)
CoinDCX costs 0.075% a side (the same fee is a bigger share of the smaller 2-minute stops). Train 2020-22, test 2023 ->, last 12 months."""
import io, os, runpy, urllib.request, zipfile
from datetime import date
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
FEE = 0.00075


def load1m(sym, start):
    t = date.today(); y1, m1 = (t.year, t.month - 1) if t.month > 1 else (t.year - 1, 12); out = []; y, m = start
    while (y, m) <= (y1, m1):
        u = f"https://data.binance.vision/data/futures/um/monthly/klines/{sym}/1m/{sym}-1m-{y}-{m:02d}.zip"
        try:
            z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(u, timeout=120).read()))
            d = pd.read_csv(z.open(z.namelist()[0]), header=None, usecols=[0, 1, 2, 3, 4, 5])
            out.append(d[pd.to_numeric(d[0], errors="coerce").notna()].astype(float))
        except Exception as ex:  # noqa: BLE001
            print(f"R| {y}-{m:02d} missing ({str(ex)[:40]})", flush=True)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    d = pd.concat(out); d.columns = ["t", "o", "h", "l", "c", "v"]; d["t"] = pd.to_datetime(d.t, unit="ms")
    return d.drop_duplicates("t").set_index("t").sort_index()


def bars(d1, mins):
    return d1.resample(f"{mins}min").agg({"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"}).dropna()


def st(T, a, b):
    m = (T.t >= a) & (T.t < b); r = T.r[m]; yrs = max((pd.Timestamp(b) - pd.Timestamp(a)).days / 365.25, 0.1)
    if not len(r):
        return "no trades"
    eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
    return f"{len(r) / yrs:.0f}/yr avg {r.mean():+.2f}R {r.sum() / yrs:+.0f}R/yr worst run {dd:+.0f}R"


d1 = load1m("ETHUSDT", (2026, 6) if os.environ.get("PILOT") else (2020, 1))
end = d1.index[-1]; L12 = end - pd.Timedelta(days=365); E = end + pd.Timedelta(days=1)
print(f"R| ETH 1m: {d1.index[0].date()} -> {end.date()}, {len(d1):,} bars", flush=True)
for lab, mins, bwn in (("5-min (control)", 5, 480), ("2-min SAME BARS", 2, 480), ("2-min SAME TIME", 2, 1200)):
    d = bars(d1, mins)
    for W in (0.02, 0.06):
        T = M["trades"](d, 0.001, 0.002, 0.002, 0, wide=W, bb="both", f2w=0.003, bwn=bwn).copy()
        if not len(T):
            print(f"R| {lab} out {W * 100:.0f}%: no trades", flush=True); continue
        T["r"] = T.R - 2 * FEE / T.riskpct
        for cap in (None, 0.0035):
            S = T if cap is None else T[T.riskpct <= cap]
            print(f"R| {lab:16s} out {W * 100:.0f}% {'no cap  ' if cap is None else 'cap 0.35%'} | median stop {S.riskpct.median() * 100:.2f}% | "
                  f"2020-22: {st(S, '2020-01-01', '2023-01-01')} | 2023->: {st(S, '2023-01-01', E)} | last 12m: {st(S, L12, E)}", flush=True)
