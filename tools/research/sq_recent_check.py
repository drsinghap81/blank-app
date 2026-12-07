"""7 Dec 2026 (Amritpal: "No orders are triggering on 5 min squeeze yet"): replay the LIVE ETH squeeze books (tools/live_server/crypto_sq.Book,
the bot's own code) on Binance ETH-USDT perpetual 5m bars from 1 Nov to the last full day, and list every setup and fill since 1 Dec, so
we can see whether the live bot (on since 5 Dec) should have traded. Daily Binance files for this month, monthly for last month."""
import io, os, sys, urllib.request, zipfile
from datetime import date, timedelta
import pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(os.path.dirname(HERE), "live_server"))
import crypto_sq as S


def get(u):
    try:
        z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(u, timeout=60).read()))
        d = pd.read_csv(z.open(z.namelist()[0]), header=None, usecols=[0, 1, 2, 3, 4, 5])
        return d[pd.to_numeric(d[0], errors="coerce").notna()].astype(float)
    except Exception as ex:  # noqa: BLE001
        print(f"R| missing {u.rsplit('/', 1)[-1]} ({str(ex)[:40]})", flush=True); return None


sym = "ETHUSDT"; base = "https://data.binance.vision/data/futures/um"
parts = [get(f"{base}/monthly/klines/{sym}/5m/{sym}-5m-2026-10.zip"), get(f"{base}/monthly/klines/{sym}/5m/{sym}-5m-2026-11.zip")]
t = date(2026, 12, 1)
while t < date.today():
    parts.append(get(f"{base}/daily/klines/{sym}/5m/{sym}-5m-{t}.zip")); t += timedelta(days=1)
d = pd.concat([p for p in parts if p is not None]); d.columns = ["t", "o", "h", "l", "c", "v"]
d["t"] = pd.to_datetime(d.t, unit="ms"); d = d.drop_duplicates("t").set_index("t").sort_index()
print(f"R| bars {d.index.min()} -> {d.index.max()} ({len(d)})", flush=True)
tt = (d.index.astype("int64") // 10**9).values; o, h, l, c = (d[k].values.astype(float) for k in "ohlc")
S.TRADES_KEEP = 10**9
for name, W in S.BOOKS.items():
    if name == "15m Q":
        continue
    B = S.Book(W); B.d["trades"] = []
    for i in range(len(c)):
        B.minute(int(tt[i]), o[i], h[i], l[i], True)
        B.bar_close(int(tt[i]), o, h, l, c, i)
    T = [x for x in B.d["trades"] if pd.Timestamp(x["ets"], unit="s") >= pd.Timestamp("2026-11-20")]
    print(f"R| book {name}: {len(T)} trades since 20 Nov", flush=True)
    for x in T:
        print(f"R|   {pd.Timestamp(x['ets'], unit='s')} UTC " + str({k: v for k, v in x.items() if k not in ('ets',)})[:300], flush=True)
    st = [x for x in B.d["setups"] if str(x.get("sbar", "")) >= "2026-12-01" or (isinstance(x.get("sbar"), (int, float)) and x["sbar"] >= 1764547200)]
    print(f"R| book {name}: setups since 1 Dec: {len(st)}", flush=True)
    for x in st[-15:]:
        print("R|   setup " + str(x)[:300], flush=True)
    print(f"R| book {name}: open now {B.d.get('pos')}, pending {B.d.get('pend')}", flush=True)
# the 15-minute quiet-hours book
try:
    d15 = d.resample("15min").agg(dict(o="first", h="max", l="min", c="last")).dropna()
    t15 = (d15.index.astype("int64") // 10**9).values; o2, h2, l2, c2 = (d15[k].values.astype(float) for k in "ohlc")
    B = S.Book(S.BOOKS["15m Q"], tf=900, quiet=True); B.d["trades"] = []
    for i in range(len(c2)):
        B.minute(int(t15[i]), o2[i], h2[i], l2[i], True)
        B.bar_close(int(t15[i]), o2, h2, l2, c2, i)
    T = [x for x in B.d["trades"] if pd.Timestamp(x["ets"], unit="s") >= pd.Timestamp("2026-11-20")]
    print(f"R| book 15m Q: {len(T)} trades since 20 Nov", flush=True)
    for x in T:
        print(f"R|   {pd.Timestamp(x['ets'], unit='s')} UTC {x['side']} entry {x.get('entry')} exit {x.get('exit')} {x.get('why', '')} R {x.get('R')}", flush=True)
except Exception as ex:  # noqa: BLE001
    print(f"R| 15m Q replay failed: {ex}", flush=True)
# cross-check: whole Oct -> Dec in the bot replay and in the backtest engine (same rules), to show the replay itself finds trades
import runpy
M = runpy.run_path(os.path.join(HERE, "crypto_sma_squeeze.py"), run_name="lib")
for W in (0.02, 0.06):
    B = S.Book(W); B.d["trades"] = []
    for i in range(len(c)):
        B.minute(int(tt[i]), o[i], h[i], l[i], True)
        B.bar_close(int(tt[i]), o, h, l, c, i)
    T = M["trades"](d, S.F1, S.F2, S.G, 0, wide=W, bb="both", f2w=S.F2W)
    print(f"R| {W * 100:g}% Oct 1 -> Dec 6: bot replay {len(B.d['trades'])} trades, engine {len(T)} trades; engine last 5: "
          + "; ".join(f"{x.t} {x.side} {x.R:+.2f}R" for x in list(T.itertuples())[-5:]), flush=True)
s20 = d.c.rolling(20).mean(); s200 = d.c.rolling(200).mean()
gap = ((s20 - s200).abs() / d.c); slope = (s200 - s200.shift(24)).abs() / d.c
z = pd.DataFrame(dict(gap=gap, slope=slope)).loc["2026-12-01":]
print(f"R| since 1 Dec: bars with 20/200 within {S.F2 * 100:g}%: {(z.gap <= S.F2).sum()} of {len(z)}; and 200 flat (<= {S.F2W * 100:g}% / 2h): "
      f"{((z.gap <= S.F2) & (z.slope <= S.F2W)).sum()}; median gap {z.gap.median() * 100:.2f}%, median 2h slope {z.slope.median() * 100:.2f}%", flush=True)
