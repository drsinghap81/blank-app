"""Popular scalping strategies on BTC / ETH (29 Nov 2026, Amritpal: "Can you search any scaling strategy" -> scalping -> "Yes" to testing
the three most-used ones honestly with costs).
  EMA   9/21 pullback: the 9 EMA is above the 21 EMA (crossed within the last 30 bars); a bar's low touches the 9 EMA and it closes
        above it -> long at the next open; stop = lowest low of the last 5 bars; target 2R (also 1.5R). Short mirror.
  VWAP  bounce: up session = close above the UTC-day VWAP and VWAP rising (vs 30 bars ago); a bar's low touches VWAP, it closes above
        it on volume above its 20-bar average -> long next open; stop = that bar's low - 0.05%; target 1.5R. Short mirror.
  RSI   30/70 snap-back: RSI(14) crosses back above 30 -> long next open; stop = lowest low of the last 10 bars; target 1.5R.
        Short when RSI crosses back below 70.
Every trade: one position at a time per coin; a bar touching stop and target = stop first; time stop 48 bars (EMA), 60 (VWAP),
30 (RSI) -> out at that close. Costs per round trip: 0 (gross edge), 0.05% (CoinDCX maker / limit orders), 0.15% (taker / market).
Data: Binance public klines - 5-minute Jan 2020 -> now; 1-minute for the last 12 months. Periods: last 12 m, 2025-26, whole.
Results in R (risk units) and % of price per trade, trades a day. Prints R| lines."""
import io
import urllib.request
import zipfile
from datetime import date, timedelta

import numpy as np
import pandas as pd

COSTS = (0.0, 0.0005, 0.0015)


def load(sym, tf, start):
    frames = []; today = date.today(); d = start; urls = []
    while d < today.replace(day=1):
        urls.append(f"https://data.binance.vision/data/spot/monthly/klines/{sym}/{tf}/{sym}-{tf}-{d:%Y-%m}.zip")
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    d = today.replace(day=1)
    while d < today:
        urls.append(f"https://data.binance.vision/data/spot/daily/klines/{sym}/{tf}/{sym}-{tf}-{d:%Y-%m-%d}.zip"); d += timedelta(days=1)
    for u in urls:
        try:
            z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(u, timeout=60).read()))
            frames.append(pd.read_csv(z.open(z.namelist()[0]), header=None, usecols=[0, 1, 2, 3, 4, 5]))
        except Exception as ex:  # noqa: BLE001
            print(f"R| skip {u.rsplit('/', 1)[-1]} ({str(ex)[:30]})", flush=True)
    x = pd.concat(frames); x.columns = ["t", "o", "h", "l", "c", "v"]
    t = x.t.astype("int64"); t = np.where(t > 1e14, t // 1000, t)
    x.index = pd.to_datetime(t, unit="ms"); x = x.drop(columns="t").astype(float)
    return x[~x.index.duplicated()].sort_index()


def rsi(c, n=14):
    d = np.diff(c, prepend=c[0]); up = np.where(d > 0, d, 0.0); dn = np.where(d < 0, -d, 0.0)
    au = pd.Series(up).ewm(alpha=1 / n, adjust=False).mean().to_numpy(); ad = pd.Series(dn).ewm(alpha=1 / n, adjust=False).mean().to_numpy()
    return 100 - 100 / (1 + au / np.maximum(ad, 1e-12))


def signals(x, strat):
    """-> list of (i, side, stop, target_R, max_bars): signal at bar i's close, entry at bar i+1's open."""
    o, h, l, c, v = (x[k].to_numpy() for k in ("o", "h", "l", "c", "v")); n = len(c); out = []
    if strat == "EMA":
        e9 = pd.Series(c).ewm(span=9, adjust=False).mean().to_numpy(); e21 = pd.Series(c).ewm(span=21, adjust=False).mean().to_numpy()
        up = e9 > e21
        flip = np.r_[False, up[1:] != up[:-1]]
        last_flip = pd.Series(np.where(flip, np.arange(n), np.nan)).ffill().to_numpy()
        lo5 = pd.Series(l).rolling(5).min().to_numpy(); hi5 = pd.Series(h).rolling(5).max().to_numpy()
        for i in range(30, n - 1):
            if np.isnan(last_flip[i]) or i - last_flip[i] > 30:
                continue
            if up[i] and l[i] <= e9[i] < c[i]:
                out.append((i, 1, lo5[i], 2.0, 48))
            elif (not up[i]) and h[i] >= e9[i] > c[i]:
                out.append((i, -1, hi5[i], 2.0, 48))
    elif strat == "VWAP":
        day = x.index.normalize(); tp = (h + l + c) / 3
        vw = (pd.Series(tp * v).groupby(day).cumsum() / pd.Series(v).groupby(day).cumsum().replace(0, np.nan)).to_numpy()
        vma = pd.Series(v).rolling(20).mean().to_numpy()
        for i in range(31, n - 1):
            if np.isnan(vw[i]) or np.isnan(vw[i - 30]) or not v[i] > vma[i]:
                continue
            if c[i] > vw[i] and vw[i] > vw[i - 30] and l[i] <= vw[i]:
                out.append((i, 1, l[i] * 0.9995, 1.5, 60))
            elif c[i] < vw[i] and vw[i] < vw[i - 30] and h[i] >= vw[i]:
                out.append((i, -1, h[i] * 1.0005, 1.5, 60))
    else:
        r = rsi(c); lo10 = pd.Series(l).rolling(10).min().to_numpy(); hi10 = pd.Series(h).rolling(10).max().to_numpy()
        for i in range(30, n - 1):
            if r[i - 1] < 30 <= r[i]:
                out.append((i, 1, lo10[i], 1.5, 30))
            elif r[i - 1] > 70 >= r[i]:
                out.append((i, -1, hi10[i], 1.5, 30))
    return out


def run(x, sig, tR=None):
    o, h, l, c = (x[k].to_numpy() for k in ("o", "h", "l", "c")); n = len(c); idx = x.index
    out = []; busy = -1
    for (i, side, stop, R, mb) in sig:
        if i <= busy or i + 1 >= n:
            continue
        j = i + 1; e = o[j]; risk = (e - stop) * side
        if not risk > e * 0.0003:                       # stop must be on the right side and at least 0.03% away
            continue
        R = tR or R; tgt = e + side * R * risk; px = None; k = j
        for k in range(j, min(n, j + mb)):
            if (side > 0 and l[k] <= stop) or (side < 0 and h[k] >= stop):
                px = (min(o[k], stop) if side > 0 else max(o[k], stop)) if k > j else stop; break
            if (side > 0 and h[k] >= tgt) or (side < 0 and l[k] <= tgt):
                px = (max(o[k], tgt) if side > 0 else min(o[k], tgt)) if k > j else tgt; break
        if px is None:
            k = min(n - 1, j + mb - 1); px = c[k]
        out.append((idx[j], side, side * (px / e - 1), risk / e))
        busy = k
    return pd.DataFrame(out, columns=["t", "side", "gross", "risk"])


def report(T, a, b, lab):
    Z = T[(T.t >= a) & (T.t < b)]
    if not len(Z):
        return f"R|   {lab}: no trades"
    days = max(1, (b - a).days)
    cells = []
    for cst in COSTS:
        net = Z.gross - cst; Rn = net / Z.risk
        eq = (1 + net).cumprod(); yrs = days / 365.25
        cg = (eq.iloc[-1] ** (1 / yrs) - 1) * 100 if eq.iloc[-1] > 0 else -100
        cells.append(f"cost {cst * 100:.2f}%: {Rn.mean():+.3f}R {net.mean() * 100:+.3f}%/tr {cg:+7.1f}%/yr")
    return (f"R|   {lab}: {len(Z) / days:5.1f}/day won {(Z.gross > 0).mean() * 100:3.0f}% stop {Z.risk.median() * 100:.2f}% | " + " | ".join(cells))


def main():
    for sym in ("BTCUSDT", "ETHUSDT"):
        today = date.today()
        for tf, start in (("5m", date(2020, 1, 1)), ("1m", (today.replace(day=1) - timedelta(days=365)).replace(day=1))):
            x = load(sym, tf, start)
            end = x.index[-1] + pd.Timedelta(minutes=5); a12 = end - pd.DateOffset(years=1)
            print(f"R| ===== {sym} {tf}: {x.index[0]:%Y-%m-%d} -> {end:%Y-%m-%d} ({len(x):,} bars)", flush=True)
            for st in ("EMA", "VWAP", "RSI"):
                sig = signals(x, st)
                for tR in ((None, 1.5) if st == "EMA" else (None,)):
                    T = run(x, sig, tR)
                    for side, nm in ((None, "both"), (1, "long")):
                        Z = T if side is None else T[T.side == 1]
                        tag = f"{st}{'' if tR is None else ' 1.5R'} {nm}"
                        print(report(Z, a12, end, f"{tag:13} last 12m"), flush=True)
                        if tf == "5m":
                            print(report(Z, pd.Timestamp("2025-01-01"), end, f"{tag:13} 2025-26 "), flush=True)
                            print(report(Z, x.index[0], end, f"{tag:13} 2020-26 "), flush=True)


if __name__ == "__main__":
    main()
