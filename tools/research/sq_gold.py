"""13 Dec 2026 (Amritpal: "Have you checked our existing strategy of ETH on XAU coindcx" -> "Yes" to a longer test).
The 5 Dec test (sq_tradfi.py) used CoinDCX's own commodity futures with only 3-12 months of history. Here: today's exact live books
(crypto_sq.py) on longer gold data - Binance PAXG (tokenised gold, spot 5m from 2020; USDT-M futures where listed) and Binance
XAUUSDT USDT-M futures where listed - with ETH as the reference.
  2%    : 5m, BB walk + squeeze, out at 2% apart, stop <= 0.35% (MAXR_5M, live since 12 Dec)
  6%    : the same, out at 6% apart
  15m Q : 15m bars from 5m, setups on candles closing 19:00-12:59 UTC, out at 2% apart, no stop cap
Costs: CoinDCX 0.075% a side. Note: the 2% / 6% exits and the 0.20-0.30% SMA tests were tuned on ETH; gold moves about a third as
much, so they are tested as they are (the live bot would run them unchanged)."""
import io, os, runpy, urllib.request, zipfile
from datetime import date
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__))
M = runpy.run_path(os.path.join(HERE, "crypto_sma_squeeze.py"), run_name="lib")
FEE = 0.00075; CAP = 0.0035; Q = set(range(19, 24)) | set(range(0, 13))


def load_spot(sym, start):
    t = date.today(); out = []
    for y in range(start[0], t.year + 1):
        for m in range(1, 13):
            if (y, m) < start or (y, m) >= (t.year, t.month):
                continue
            u = f"https://data.binance.vision/data/spot/monthly/klines/{sym}/5m/{sym}-5m-{y}-{m:02d}.zip"
            try:
                z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(u, timeout=60).read()))
                d = pd.read_csv(z.open(z.namelist()[0]), header=None, usecols=[0, 1, 2, 3, 4, 5]); out.append(d.astype(float))
            except Exception:  # noqa: BLE001
                pass
    d = pd.concat(out); d.columns = ["t", "o", "h", "l", "c", "v"]
    t_ = d.t.astype("int64"); t_ = np.where(t_ > 1e14, t_ // 1000, t_); d["t"] = pd.to_datetime(t_, unit="ms")
    return d.drop_duplicates("t").set_index("t").sort_index()


def rep(lab, d, T, cap=None):
    if T is None or not len(T):
        print(f"R| {lab}: no trades", flush=True); return
    if cap:
        T = T[T.riskpct <= cap]
    r = T.R - 2 * FEE / T.riskpct
    yrs = max((d.index[-1] - d.index[230]).days / 365.25, 0.1)
    eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min() if len(eq) else 0
    by = r.groupby(T.t.dt.year).sum(); rec = r[T.t >= d.index[-1] - pd.Timedelta(days=365)]
    print(f"R| {lab} | {len(T) / yrs:.0f}/yr avg {r.mean():+.2f}R | {r.sum() / yrs:+.0f}R/yr | worst run {dd:+.0f}R | last 12m {rec.sum():+.0f}R ({len(rec)} tr) | "
          f"median stop {100 * T.riskpct.median():.2f}% | by year {', '.join(f'{y} {v:+.0f}' for y, v in sorted(by.items(), reverse=True))}", flush=True)


def books(name, d5):
    if d5 is None or len(d5) < 20000:
        print(f"R| {name}: too little data", flush=True); return
    d15 = d5.resample("15min").agg(dict(o="first", h="max", l="min", c="last")).dropna()
    print(f"R| {name}: {d5.index[0].date()} -> {d5.index[-1].date()}, daily range median {100 * ((d5.h.resample('D').max() / d5.l.resample('D').min()) - 1).median():.2f}%", flush=True)
    rep(f"{name} 2% (live)  ", d5, M["trades"](d5, 0.001, 0.002, 0.002, 0, wide=0.02, bb="both", f2w=0.003), CAP)
    rep(f"{name} 6% (live)  ", d5, M["trades"](d5, 0.001, 0.002, 0.002, 0, wide=0.06, bb="both", f2w=0.003), CAP)
    rep(f"{name} 15m Q (live)", d15, M["trades"](d15, 0.001, 0.002, 0.002, 0, wide=0.02, hours=Q))


P = os.environ.get("PILOT") == "1"
books("ETH futures (reference)", M["load"]("ETHUSDT", (2025, 1) if P else (2020, 1)))
try:
    books("PAXG spot", load_spot("PAXGUSDT", (2025, 1) if P else (2020, 1)))
except Exception as e:  # noqa: BLE001
    print("R| PAXG spot failed", str(e)[:80])
for s in ("PAXGUSDT", "XAUUSDT"):
    try:
        books(f"{s} futures", M["load"](s, (2023, 1)))
    except Exception as e:  # noqa: BLE001
        print(f"R| {s} futures: none ({str(e)[:60]})")
