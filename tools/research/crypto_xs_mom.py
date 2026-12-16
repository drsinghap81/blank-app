"""Edge Scout 17 Dec 2026, P1: cross-sectional (relative) momentum across coins, weekly (Liu, Tsyvinski & Wu 2022, J. Finance,
"Common risk factors in cryptocurrency": coin momentum over 1-4 weeks). Public idea; no rules of Amritpal's own systems.

Universe: a fixed list of ~64 Binance USDT pairs that were large coins at some point 2018-21, INCLUDING later losers / delisted ones
(LUNA classic cut at 12 May 2022, WAVES, XMR, OMG, MATIC, FTM ...) so the list is not just today's survivors. Daily klines from
data.binance.vision with quote volume. Each week at the Sunday UTC close: eligible = >= 90 days of history and 30-day average
quote volume >= $10 m. Rank by the last L-day return (L = 7 / 14 / 28), hold the top 5 equal weight for one week.
Gate variant: hold cash unless BTC closes above its 140-day (20-week) SMA. Costs on turnover: 0.075% per side (0.15% round trip,
CoinDCX) and 0.15% per side (0.30% round trip). A coin whose data ends mid-week exits at its last close.
Baselines: equal weight all eligible coins (weekly), BTC buy and hold, BTC with the same gate, random 5 eligible coins (3 seeds).
Train = Jul 2018 - Dec 2022, test = 2023 ->, last 12 months. Prints R| lines."""
import io
import os
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import numpy as np
import pandas as pd

PILOT = os.environ.get("PILOT") == "1"
COINS = ("BTC ETH BNB XRP ADA DOGE SOL DOT LTC BCH LINK TRX XLM EOS ETC XMR NEO VET ATOM XTZ ALGO FIL UNI AAVE AVAX MATIC LUNA FTT "
         "NEAR SAND MANA AXS ICP THETA EGLD HBAR ZEC DASH IOTA ONT QTUM ZIL WAVES KSM SUSHI CRV CHZ ENJ BAT COMP MKR SNX GRT 1INCH "
         "RUNE FTM YFI LRC OMG ICX ZRX KAVA BAND").split()
if PILOT:
    COINS = COINS[:12]
START = date(2021, 1, 1) if PILOT else date(2018, 1, 1)
CUT = {"LUNA": "2022-05-12"}


def fetch(u):
    try:
        z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(u, timeout=60).read()))
        return pd.read_csv(z.open(z.namelist()[0]), header=None, usecols=[0, 4, 7])
    except Exception:  # noqa: BLE001
        return None


def load(coin):
    sym = coin + "USDT"; urls = []; d = START; today = date.today()
    while d < today.replace(day=1):
        urls.append(f"https://data.binance.vision/data/spot/monthly/klines/{sym}/1d/{sym}-1d-{d:%Y-%m}.zip")
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    d = today.replace(day=1)
    while d < today:
        urls.append(f"https://data.binance.vision/data/spot/daily/klines/{sym}/1d/{sym}-1d-{d:%Y-%m-%d}.zip"); d += timedelta(days=1)
    with ThreadPoolExecutor(12) as ex:
        fr = [f for f in ex.map(fetch, urls) if f is not None]
    if not fr:
        return None
    x = pd.concat(fr); x.columns = ["t", "c", "qv"]
    t = x.t.astype("int64"); t = np.where(t > 1e14, t // 1000, t)
    x.index = pd.to_datetime(t, unit="ms").normalize(); x = x.drop(columns="t").astype(float)
    x = x[~x.index.duplicated()].sort_index()
    if coin in CUT:
        x = x[x.index < CUT[coin]]
    return x


def stats(r, a, b):
    z = r[(r.index >= a) & (r.index < b)]
    if len(z) < 4:
        return None
    eq = (1 + z).cumprod(); yrs = (z.index[-1] - z.index[0]).days / 365.25 + 7 / 365.25
    cagr = eq.iloc[-1] ** (1 / yrs) - 1; dd = (eq / eq.cummax().clip(lower=1) - 1).min()
    run = mx = 0
    for v in z:
        run = run + 1 if v < 0 else 0; mx = max(mx, run)
    return cagr, dd, cagr / abs(dd) if dd < 0 else np.nan, mx


def line(lab, r, end):
    out = []
    for per, a, b in (("train 2018-22", pd.Timestamp("2018-07-01"), pd.Timestamp("2023-01-01")),
                      ("test 2023+", pd.Timestamp("2023-01-01"), end + pd.Timedelta(days=8)),
                      ("last 12m", end - pd.DateOffset(years=1), end + pd.Timedelta(days=8))):
        s = stats(r, a, b)
        out.append(f"{per}: -" if s is None else f"{per}: CAGR {s[0] * 100:+.1f}% DD {s[1] * 100:.1f}% r/dd {s[2]:.2f} worst run {s[3]}w")
    yrs = " ".join(f"{y}:{((1 + r[r.index.year == y]).prod() - 1) * 100:+.0f}" for y in sorted(set(r.index.year), reverse=True))
    print(f"R| {lab} | " + " | ".join(out) + f" | years {yrs}", flush=True)


def main():
    data = {}
    for c in COINS:
        x = load(c)
        if x is not None and len(x) > 120:
            data[c] = x
    print(f"R| coins loaded {len(data)} of {len(COINS)}: " + " ".join(f"{c}({v.index[0]:%Y-%m}..{v.index[-1]:%Y-%m})" for c, v in data.items()), flush=True)
    C = pd.DataFrame({c: v.c for c, v in data.items()}).sort_index()
    Q = pd.DataFrame({c: v.qv for c, v in data.items()}).reindex(C.index)
    last_valid = {c: C[c].last_valid_index() for c in C}
    Cf = C.ffill(limit=10)
    for c in C:                                    # no prices after a coin's data ends
        Cf.loc[Cf.index > last_valid[c], c] = np.nan
    age = C.notna().cumsum(); qv30 = Q.rolling(30, min_periods=20).mean()
    btc = C["BTC"]; gate = btc > btc.rolling(140).mean()
    weeks = C.index[(C.index.dayofweek == 6) & (C.index >= pd.Timestamp(START) + pd.Timedelta(days=100))]
    end = weeks[-2]
    # one-week forward return of each coin from this Sunday close to next Sunday close (or the coin's last close)
    fwd = {}
    for i, w in enumerate(weeks[:-1]):
        n = weeks[i + 1]; p0 = Cf.loc[w]
        p1 = Cf.loc[n].copy()
        for c in C:
            if np.isnan(p1[c]) and not np.isnan(p0[c]) and last_valid[c] is not None and w < last_valid[c] <= n:
                p1[c] = C.loc[last_valid[c], c]
        fwd[w] = p1 / p0 - 1
    F = pd.DataFrame(fwd).T
    elig = {w: [c for c in C if age.loc[w, c] >= 90 and qv30.loc[w, c] >= 10e6 and not np.isnan(Cf.loc[w, c]) and not np.isnan(F.loc[w, c])]
            for w in F.index}
    print(f"R| weeks {len(F)} ({F.index[0].date()} .. {end.date()}); eligible coins a week: median {np.median([len(v) for v in elig.values()]):.0f}, min {min(len(v) for v in elig.values())}", flush=True)

    def book(pick_fn, gated, cost_side):
        rets = []; prev = {}
        for w in F.index:
            names = pick_fn(w) if (not gated or gate.loc[w]) else []
            tgt = {c: 1 / len(names) for c in names} if names else {}
            turn = sum(abs(tgt.get(c, 0) - prev.get(c, 0)) for c in set(tgt) | set(prev))
            g = sum(wt * F.loc[w, c] for c, wt in tgt.items())
            rets.append(g - turn * cost_side)
            # drift weights
            if tgt:
                tot = sum(wt * (1 + F.loc[w, c]) for c, wt in tgt.items())
                prev = {c: wt * (1 + F.loc[w, c]) / tot for c, wt in tgt.items()} if tot > 0 else {}
            else:
                prev = {}
        return pd.Series(rets, index=F.index)

    def top(L, n=5):
        def f(w):
            e = elig[w]
            if len(e) < n:
                return []
            i = C.index.get_loc(w); past = Cf.iloc[i - L] if i >= L else None
            if past is None:
                return []
            m = (Cf.loc[w, e] / past[e] - 1).dropna()
            return list(m.sort_values(ascending=False).index[:n])
        return f

    def rnd(seed, n=5):
        rs = np.random.default_rng(seed)
        return lambda w: list(rs.choice(elig[w], n, replace=False)) if len(elig[w]) >= n else []

    allc = lambda w: elig[w]  # noqa: E731
    for cost in (0.00075, 0.0015):
        tag = f"cost {cost * 200:.2f}% rt"
        btc_r = F["BTC"].fillna(0); line(f"{tag} | BTC buy and hold", btc_r, end)
        line(f"{tag} | BTC with 20-week gate", book(lambda w: ["BTC"], True, cost), end)
        line(f"{tag} | equal weight all eligible", book(allc, False, cost), end)
        line(f"{tag} | equal weight all eligible + gate", book(allc, True, cost), end)
        for s in (1, 2, 3):
            line(f"{tag} | random 5 seed {s}", book(rnd(s), False, cost), end)
        for L in (7, 14, 28):
            for gated in (False, True):
                r = book(top(L), gated, cost)
                line(f"{tag} | MOM top 5 L{L}{' + gate' if gated else ''}", r, end)
                if cost == 0.00075:
                    z = r[r.index >= "2023-01-01"]; b = btc_r[btc_r.index >= "2023-01-01"]
                    print(f"R| corr weekly vs BTC 2023+ L{L}{' gate' if gated else ''}: {np.corrcoef(z, b)[0, 1]:.2f}", flush=True)


if __name__ == "__main__":
    main()
