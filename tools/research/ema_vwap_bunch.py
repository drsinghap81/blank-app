"""16 Dec 2026 (Amritpal, on a 5-minute XAUUSD chart: "This is 9/21 with entry when price is near vwap all three are near too. Is it
worth testing" -> "yes").
Signal (5-minute bars, VWAP reset each UTC day):
  - "bunch": EMA 9, EMA 20 (or 21) and VWAP all within k x ATR(14) of each other on the signal bar or one of the 2 bars before it
    (k = 0.25 / 0.5: the lines squeezed together = a quiet spell);
  - long when EMA 9 closes above EMA 20 (cross on this bar) with the close above VWAP; short = the mirror.
  - Enter at the next bar's open. Stop: the lowest low (longs) / highest high (shorts) of the last 6 bars ("below the bunch").
Exits: T2 = target 2R | TRAIL = ride until a close back below (above) EMA 20, exit next open. Time stop 288 bars (1 day).
One trade at a time per market. A bar touching both stop and target counts as stopped.
Controls: the same cross WITHOUT the bunch filter, and RANDOM entries (same count, random direction, same stop / exits).
Costs per round trip: 0.05% (maker) and 0.15% (CoinDCX taker 0.075% a side).
Data: Binance 5m - ETH / BTC USDT-M futures and PAXG (tokenised gold) spot from 2020, XAUUSDT futures where listed."""
import os, runpy
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__))
M = runpy.run_path(os.path.join(HERE, "crypto_sma_squeeze.py"), run_name="lib")
P = os.environ.get("PILOT") == "1"
rng = np.random.default_rng(7)


def load_spot(sym, start):
    import io, urllib.request, zipfile
    from datetime import date
    t = date.today(); out = []
    for y in range(start[0], t.year + 1):
        for m in range(1, 13):
            if (y, m) < start or (y, m) >= (t.year, t.month):
                continue
            u = f"https://data.binance.vision/data/spot/monthly/klines/{sym}/5m/{sym}-5m-{y}-{m:02d}.zip"
            try:
                z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(u, timeout=60).read()))
                out.append(pd.read_csv(z.open(z.namelist()[0]), header=None, usecols=[0, 1, 2, 3, 4, 5]).astype(float))
            except Exception:  # noqa: BLE001
                pass
    d = pd.concat(out); d.columns = ["t", "o", "h", "l", "c", "v"]
    t_ = d.t.astype("int64"); t_ = np.where(t_ > 1e14, t_ // 1000, t_); d["t"] = pd.to_datetime(t_, unit="ms")
    return d.drop_duplicates("t").set_index("t").sort_index()


def prep(d, slow):
    d = d.copy()
    d["e9"] = d.c.ewm(span=9, adjust=False).mean(); d["es"] = d.c.ewm(span=slow, adjust=False).mean()
    tp = (d.h + d.l + d.c) / 3; day = d.index.floor("D")
    d["vw"] = (tp * d.v).groupby(day).cumsum() / d.v.groupby(day).cumsum().replace(0, np.nan)
    pc = d.c.shift(); tr = pd.concat([d.h - d.l, (d.h - pc).abs(), (d.l - pc).abs()], axis=1).max(axis=1)
    d["atr"] = tr.rolling(14).mean()
    hi = d[["e9", "es", "vw"]].max(axis=1); lo = d[["e9", "es", "vw"]].min(axis=1)
    d["spread"] = (hi - lo) / d.atr
    return d


def signals(d, k):
    up = (d.e9 > d.es) & (d.e9.shift() <= d.es.shift()); dn = (d.e9 < d.es) & (d.e9.shift() >= d.es.shift())
    L = up & (d.c > d.vw); S = dn & (d.c < d.vw)
    if k is not None:
        b = d.spread.rolling(3).min() <= k
        L, S = L & b, S & b
    out = np.zeros(len(d), dtype=np.int8); out[L.values] = 1; out[S.values] = -1
    return out


def run(d, sig, mode):
    o, h, l, c, es = d.o.values, d.h.values, d.l.values, d.c.values, d.es.values; n = len(c)
    lo6 = pd.Series(l).rolling(6).min().values; hi6 = pd.Series(h).rolling(6).max().values
    idx = np.nonzero(sig)[0]; free = 0; rows = []
    for i in idx:
        if i < free or i + 2 >= n or i < 30:
            continue
        s = sig[i]; e = o[i + 1]; stop = lo6[i] if s > 0 else hi6[i]; risk = (e - stop) * s
        if not risk > 0 or not np.isfinite(risk):
            continue
        end = min(n - 1, i + 1 + 288); seg = slice(i + 1, end + 1)
        hs = np.nonzero((l[seg] <= stop) if s > 0 else (h[seg] >= stop))[0]
        j_stop = hs[0] if len(hs) else None
        if mode == "T2":
            tg = e + 2 * risk * s
            ht = np.nonzero((h[seg] >= tg) if s > 0 else (l[seg] <= tg))[0]
            j_t = ht[0] if len(ht) else None
            if j_stop is not None and (j_t is None or j_stop <= j_t):
                R, j = -1.0, j_stop
            elif j_t is not None:
                R, j = 2.0, j_t
            else:
                j = end - (i + 1); R = (c[end] - e) * s / risk
        else:
            xs = np.nonzero((c[seg] < es[seg]) if s > 0 else (c[seg] > es[seg]))[0]
            j_x = xs[0] if len(xs) else None
            if j_stop is not None and (j_x is None or j_stop <= j_x):
                R, j = -1.0, j_stop
            elif j_x is not None:
                j = j_x; px = o[min(n - 1, i + 2 + j)]; R = (px - e) * s / risk; j += 1
            else:
                j = end - (i + 1); R = (c[end] - e) * s / risk
        free = i + 2 + j
        rows.append((d.index[i], s, R, risk / e))
    return pd.DataFrame(rows, columns=["t", "s", "R", "rp"])


def rep(lab, d, T):
    if T is None or not len(T):
        print(f"R| {lab}: no trades", flush=True); return
    yrs = max((d.index[-1] - d.index[0]).days / 365.25, 0.1)
    n5, n15 = T.R - 0.0005 / T.rp, T.R - 0.0015 / T.rp
    by = n15.groupby(T.t.dt.year).sum(); rec = T.t >= d.index[-1] - pd.Timedelta(days=365)
    print(f"R| {lab:34s} | {len(T) / yrs:4.0f}/yr won {(T.R > 0).mean() * 100:3.0f}% | gross {T.R.mean():+.3f}R | net 0.05% {n5.mean():+.3f}R ({n5.sum() / yrs:+5.0f}R/yr) "
          f"| net 0.15% {n15.mean():+.3f}R ({n15.sum() / yrs:+5.0f}R/yr) | last 12m @0.15% {n15[rec].sum():+5.0f}R | median stop {T.rp.median() * 100:.2f}% "
          f"| by year @0.15% {', '.join(f'{y} {v:+.0f}' for y, v in sorted(by.items(), reverse=True))}", flush=True)


def market(name, d):
    if d is None or len(d) < 20000:
        print(f"R| {name}: too little data", flush=True); return
    print(f"R| == {name}: {d.index[0].date()} -> {d.index[-1].date()}", flush=True)
    for slow in (20, 21):
        x = prep(d, slow)
        for k in (0.25, 0.5, None):
            sg = signals(x, k)
            for mode in ("T2", "TRAIL"):
                rep(f"{name} 9/{slow} {'bunch<=' + str(k) + ' ATR' if k else 'no bunch filter'} {mode}", x, run(x, sg, mode))
            if k == 0.5 and slow == 20:
                nb = int((sg != 0).sum()); rs = np.zeros(len(sg), dtype=np.int8)
                pos = rng.choice(np.arange(50, len(sg) - 300), size=nb, replace=False); rs[pos] = rng.choice([-1, 1], size=nb)
                for mode in ("T2", "TRAIL"):
                    rep(f"{name} RANDOM entries {mode}", x, run(x, rs, mode))


st = (2025, 1) if P else (2020, 1)
for nm, fn in (("PAXG spot (gold)", lambda: load_spot("PAXGUSDT", st)), ("XAUUSDT futures (gold)", lambda: M["load"]("XAUUSDT", (2025, 1))),
               ("ETH futures", lambda: M["load"]("ETHUSDT", st)), ("BTC futures", lambda: M["load"]("BTCUSDT", st))):
    try:
        market(nm, fn())
    except Exception as e:  # noqa: BLE001
        print(f"R| {nm} failed: {str(e)[:100]}", flush=True)
