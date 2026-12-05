"""5 Dec 2026 (Amritpal: "Does this work on US futures that are listed on coindcx"): CoinDCX lists no US stock / index futures, but it
does list commodity perpetuals - XAU (gold), XAG (silver), CL (crude), NATGAS, COPPER (+ PAXG, a gold token). The ETH squeeze rules
(5m + BB walk/squeeze; 15m quiet hours; 15m BB squeeze) on their 5-minute history: Binance USDT-M where it exists, else CoinDCX's own
candles. Costs 0.075% a side (CoinDCX taker). R| lines."""
import os, runpy, time, json, urllib.request
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sq_coins.py"), run_name="lib") if False else None
S = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
Q = set(range(19, 24)) | set(range(0, 13)); FEE = 0.00075


def rep(sym, d, lab, T):
    if not len(T):
        print(f"R| {sym} {lab}: no trades", flush=True); return
    r = T.R - 2 * FEE / T.riskpct
    yrs = max((d.index[-1] - d.index[min(230, len(d) - 1)]).days / 365.25, 0.05)
    eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
    by = r.groupby(T.t.dt.year).sum(); rec = r[T.t >= d.index[-1] - pd.Timedelta(days=365)]
    print(f"R| {sym} {lab} | {len(T)} tr ({len(T) / yrs:.0f}/yr) avg {r.mean():+.2f}R | {r.sum() / yrs:+.0f}R/yr | worst run {dd:+.0f}R | last 12m {rec.sum():+.0f}R | "
          f"by year {', '.join(f'{y} {v:+.0f}' for y, v in sorted(by.items(), reverse=True))}", flush=True)


def dcx(pair):
    out = []; now = int(time.time()); t1 = now
    for _ in range(400):                      # walk back 2 days at a time until CoinDCX returns nothing
        t0 = t1 - 2 * 86400
        u = f"https://public.coindcx.com/market_data/candlesticks?pair={pair}&from={t0}&to={t1}&resolution=5&pcode=f"
        try:
            rows = json.loads(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read()).get("data") or []
        except Exception:  # noqa: BLE001
            rows = []
        if not rows:
            break
        out += [(x["time"] / 1000 if x["time"] > 1e11 else x["time"], float(x["open"]), float(x["high"]), float(x["low"]), float(x["close"])) for x in rows]
        t1 = t0; time.sleep(0.2)
    if not out:
        return None
    d = pd.DataFrame(out, columns=["t", "o", "h", "l", "c"]).drop_duplicates("t"); d["t"] = pd.to_datetime(d.t, unit="s")
    return d.set_index("t").sort_index()


for name, bsym, pair in (("Gold XAU", "XAUUSDT", "B-XAU_USDT"), ("Silver XAG", "XAGUSDT", "B-XAG_USDT"), ("Crude CL", "CLUSDT", "B-CL_USDT"),
                         ("Natgas", "NATGASUSDT", "B-NATGAS_USDT"), ("Copper", "COPPERUSDT", "B-COPPER_USDT"), ("PAXG gold token", "PAXGUSDT", "B-PAXG_USDT")):
    d = None; src = ""
    try:
        d = S["load"](bsym, (2021, 1)); src = "Binance"
    except Exception:  # noqa: BLE001
        d = None
    if d is None or len(d) < 20000:
        d = dcx(pair); src = "CoinDCX"
    if d is None or len(d) < 3000:
        print(f"R| {name}: too little 5-minute history ({0 if d is None else len(d)} bars)", flush=True); continue
    d = d[["o", "h", "l", "c"]]
    print(f"R| {name}: {src} {d.index[0].date()} .. {d.index[-1].date()} ({len(d)} bars)", flush=True)
    d15 = d.resample("15min").agg(dict(o="first", h="max", l="min", c="last")).dropna()
    rep(name, d, "5m  BB walk+sqz+exp (ETH live rules)", S["trades"](d, 0.001, 0.002, 0.002, 0, wide=0.02, bb="both"))
    rep(name, d15, "15m quiet hours", S["trades"](d15, 0.001, 0.002, 0.002, 0, wide=0.02, hours=Q))
    rep(name, d15, "15m BB sqz+exp", S["trades"](d15, 0.001, 0.002, 0.002, 0, wide=0.02, bb="sqz"))
    rep(name, d15, "15m all hours, out 1% apart", S["trades"](d15, 0.001, 0.002, 0.002, 0, wide=0.01))
