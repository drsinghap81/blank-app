"""Shorter-timeframe crypto strategies that are NOT plain chart scalps (4 Dec 2026, Amritpal: "can you find some shorter time frame
strategies for crypto"). The 1- and 5-minute chart scalps and the option trader's signal already failed on costs
(claude/scalping-crypto-test.md, option-trader-signal-on-crypto-test.md), so these are the hours-to-a-day ideas with a published or
structural reason to work:

  VB    Volatility breakout (Larry Williams; the common Korean crypto bot): each UTC day, buy when price rises above
        open + K x yesterday's range (K 0.5; also 0.3 / 0.7); sell at the next UTC day's open. Variant +MA: only when yesterday's
        close is above its 5-day average. Fill at the trigger (+ slip), long only.
  IM    Intraday momentum (Wen et al. 2022, crypto): if the first hour of the UTC day (00-01) is up, hold the LAST hour (23-24) long;
        down -> short (and a long-only version).
  HR    Hour-of-day seasonality, walk-forward: each year, hold only the 6 UTC hours that had the best average return over the
        previous 2 years (no look-ahead).
  FL    Flush reversion: a 1-hour candle falls more than 3 x ATR(24) and closes in the bottom third -> buy its close, exit after
        24 hours, or at a stop 2 ATR under the entry, or +2 ATR.
  R2    Connors RSI(2) on 1-hour: close above the 200-hour average and RSI(2) < 10 -> buy the close; exit when the close is above
        the 5-hour average, or after 48 hours.
  FR    Funding rate (Binance USD-M perpetual, every 8 h): (a) long the next 8 hours only after a NEGATIVE funding print (shorts
        crowded); (b) the cash-and-carry yield: long spot + short perpetual collects funding - its yearly %, market-neutral.

Data: Binance spot 1-hour klines (data.binance.vision) from Jan 2020; funding from data.binance.vision futures/um fundingRate.
Costs per round trip: 0.10% (limit / maker both sides + slip) and 0.20% (taker, as on CoinDCX futures). 1x, one position, compounded.
Periods newest first. Prints R| lines."""
import io
import os
import sys
import urllib.request
import zipfile
from datetime import date, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scalp_crypto as SC  # noqa: E402

COSTS = (0.0010, 0.0020)


def funding(sym):
    frames = []; d = date(2020, 1, 1); today = date.today()
    while d < today.replace(day=1):
        u = f"https://data.binance.vision/data/futures/um/monthly/fundingRate/{sym}/{sym}-fundingRate-{d:%Y-%m}.zip"
        try:
            z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(u, timeout=60).read()))
            f = pd.read_csv(z.open(z.namelist()[0]))
            frames.append(f)
        except Exception as ex:  # noqa: BLE001
            print(f"R| skip funding {d:%Y-%m} ({str(ex)[:30]})", flush=True)
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    if not frames:
        return None
    f = pd.concat(frames); tc = [c for c in f.columns if "time" in c.lower()][0]; rc = [c for c in f.columns if "rate" in c.lower() and "interval" not in c.lower()][0]
    t = f[tc].astype("int64"); t = np.where(t > 1e14, t // 1000, t)
    s = pd.Series(f[rc].astype(float).to_numpy(), index=pd.to_datetime(t, unit="ms")).sort_index()
    return s[~s.index.duplicated()]


def stats(T, x0, x1, label):
    """T: DataFrame entry, exit, ret (gross, fraction), side. -> per cost and period"""
    out = []
    for cost in COSTS:
        for per, a in (("last 12m", x1 - pd.DateOffset(years=1)), ("2025-26", pd.Timestamp("2025-01-01")), ("2023-26", pd.Timestamp("2023-01-01")), ("2020-26", x0)):
            Z = T[T.entry >= a]
            if not len(Z):
                continue
            r = Z.ret - cost; eq = (1 + r).cumprod(); yrs = max((x1 - max(a, x0)).days / 365.25, 0.25)
            cagr = eq.iloc[-1] ** (1 / yrs) - 1; dd = (eq / eq.cummax().clip(lower=1) - 1).min()
            out.append(f"{per}: {len(Z)} tr ({len(Z) / yrs / 365.25:.2f}/day) avg {r.mean() * 100:+.3f}% win {(r > 0).mean() * 100:.0f}% CAGR {cagr * 100:+.1f}% DD {dd * 100:.0f}%")
        print(f"R| {label} | cost {cost * 100:.2f}% | " + " | ".join(out), flush=True); out = []


def hold(x, label):
    x1 = x.index[-1]
    s = []
    for per, a in (("last 12m", x1 - pd.DateOffset(years=1)), ("2025-26", pd.Timestamp("2025-01-01")), ("2023-26", pd.Timestamp("2023-01-01")), ("2020-26", x.index[0])):
        z = x.c[x.index >= a]; yrs = max((x1 - z.index[0]).days / 365.25, 0.25)
        s.append(f"{per}: CAGR {((z.iloc[-1] / z.iloc[0]) ** (1 / yrs) - 1) * 100:+.1f}% DD {((z / z.cummax()) - 1).min() * 100:.0f}%")
    print(f"R| {label} HOLD | " + " | ".join(s), flush=True)


def vb(x, K, ma):
    d = x.resample("1D").agg(dict(o="first", h="max", l="min", c="last")).dropna()
    rng = (d.h - d.l).shift(1); ma5 = d.c.rolling(5).mean().shift(1); pc = d.c.shift(1)
    rows = []
    days = d.index
    for i in range(6, len(days) - 1):
        day = days[i]; trig = d.o.iloc[i] + K * rng.iloc[i]
        if ma and not pc.iloc[i] > ma5.iloc[i]:
            continue
        if d.h.iloc[i] < trig:
            continue
        H = x[(x.index >= day) & (x.index < day + pd.Timedelta(days=1))]
        hit = H[H.h >= trig]
        if not len(hit):
            continue
        e = max(trig, hit.o.iloc[0]) * 1.0002; out = d.o.iloc[i + 1]
        rows.append(dict(entry=hit.index[0], exit=days[i + 1], ret=out / e - 1))
    return pd.DataFrame(rows)


def im(x, both):
    rows = []
    for day, H in x.groupby(x.index.floor("1D")):
        if len(H) < 24:
            continue
        first = H.c.iloc[0] / H.o.iloc[0] - 1; last = H.c.iloc[23] / H.o.iloc[23] - 1
        if first > 0:
            rows.append(dict(entry=H.index[23], exit=H.index[23], ret=last))
        elif both and first < 0:
            rows.append(dict(entry=H.index[23], exit=H.index[23], ret=-last))
    return pd.DataFrame(rows)


def hr(x):
    r = (x.c / x.o - 1); hrs = x.index.hour; rows = []
    for y in range(2022, x.index[-1].year + 1):
        tr = r[(x.index.year >= y - 2) & (x.index.year < y)]
        best = tr.groupby(tr.index.hour).mean().sort_values(ascending=False).index[:6]
        z = r[(x.index.year == y) & np.isin(hrs, best)]
        # consecutive best hours count as one position (one round-trip cost per block)
        blk = None
        for t, v in z.items():
            if blk and t - blk["last"] == pd.Timedelta(hours=1):
                blk["ret"] = (1 + blk["ret"]) * (1 + v) - 1; blk["last"] = t
            else:
                if blk:
                    rows.append(dict(entry=blk["entry"], exit=blk["last"], ret=blk["ret"]))
                blk = dict(entry=t, last=t, ret=v)
        if blk:
            rows.append(dict(entry=blk["entry"], exit=blk["last"], ret=blk["ret"]))
        print(f"R|   HR {y} best UTC hours (from {y - 2}-{y - 1}): {sorted(int(b) for b in best)}", flush=True)
    return pd.DataFrame(rows)


def atr(x, n):
    pc = x.c.shift(1); tr = pd.concat([x.h - x.l, (x.h - pc).abs(), (x.l - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def fl(x):
    A = atr(x, 24).to_numpy(); o, h, l, c = (x[k].to_numpy() for k in "ohlc"); n = len(c); rows = []; i = 25
    while i < n - 25:
        a = A[i - 1]
        if (o[i] - c[i]) > 3 * a and (c[i] - l[i]) < (h[i] - l[i]) / 3:
            e = c[i]; st = e - 2 * a; tg = e + 2 * a; j = i + 1; out = None
            while j < min(n, i + 25):
                if l[j] <= st:
                    out = min(o[j], st); break
                if h[j] >= tg:
                    out = max(o[j], tg); break
                j += 1
            j = min(j, n - 1); out = out if out is not None else c[j]
            rows.append(dict(entry=x.index[i], exit=x.index[j], ret=out / e - 1)); i = j + 1; continue
        i += 1
    return pd.DataFrame(rows)


def r2(x):
    c = x.c.to_numpy(); m200 = x.c.rolling(200).mean().to_numpy(); m5 = x.c.rolling(5).mean().to_numpy(); R = SC.rsi(c, 2); n = len(c); rows = []; i = 201
    while i < n - 1:
        if c[i] > m200[i] and R[i] < 10:
            j = i + 1
            while j < min(n - 1, i + 48) and not c[j] > m5[j]:
                j += 1
            rows.append(dict(entry=x.index[i], exit=x.index[j], ret=c[j] / c[i] - 1)); i = j + 1; continue
        i += 1
    return pd.DataFrame(rows)


def fr(x, F):
    rows = []
    for t, v in F.items():
        if v < 0:
            H = x[(x.index >= t) & (x.index < t + pd.Timedelta(hours=8))]
            if len(H) >= 7:
                rows.append(dict(entry=t, exit=H.index[-1], ret=H.c.iloc[-1] / H.o.iloc[0] - 1))
    return pd.DataFrame(rows)


def main():
    for sym in ("BTCUSDT", "ETHUSDT"):
        x = SC.load(sym, "1h", date(2020, 1, 1)); x0, x1 = x.index[0], x.index[-1]
        print(f"R| ===== {sym} 1-hour {x0:%Y-%m-%d} -> {x1:%Y-%m-%d} ({len(x)} bars)", flush=True)
        hold(x, sym)
        for K in (0.3, 0.5, 0.7):
            for ma in (False, True):
                T = vb(x, K, ma)
                if len(T):
                    stats(T, x0, x1, f"{sym} VB K{K}{' +MA5' if ma else ''}")
        for both in (False, True):
            T = im(x, both)
            stats(T, x0, x1, f"{sym} IM {'long+short' if both else 'long only'}")
        stats(hr(x), x0, x1, f"{sym} HR best-6-hours walk-forward")
        T = fl(x)
        if len(T):
            stats(T, x0, x1, f"{sym} FL flush reversion")
        T = r2(x)
        if len(T):
            stats(T, x0, x1, f"{sym} R2 Connors RSI(2) 1h")
        F = funding(sym)
        if F is not None and len(F):
            T = fr(x, F)
            if len(T):
                stats(T, x0, x1, f"{sym} FR long 8h after negative funding")
            for per, a in (("last 12m", x1 - pd.DateOffset(years=1)), ("2025-26", pd.Timestamp("2025-01-01")), ("2023-26", pd.Timestamp("2023-01-01")), ("2020-26", F.index[0])):
                z = F[F.index >= a]; yrs = max((F.index[-1] - z.index[0]).days / 365.25, 0.25)
                print(f"R| {sym} FR carry (long spot + short perp collects funding): {per}: {z.sum() / yrs * 100:+.1f}%/yr before costs, "
                      f"{(z < 0).mean() * 100:.0f}% of prints negative, worst month {z.resample('ME').sum().min() * 100:+.2f}%", flush=True)


if __name__ == "__main__":
    main()
