"""Option trader's signal (RSI 60/40 + VWAP) on 1-HOUR and 4-HOUR BTC / ETH bars, trading the coin (29 Nov 2026, Amritpal: "Can we apply
option trader to btc and eth ... or a same strategy to simple buy coins" -> on 5-min it fails on costs (option-trader-signal-on-crypto-test.md)
-> "Yes try it" on 1-hour / 4-hour, where stops are 1-3% so a 0.15% cost matters less).
Signal (as the live option trader): LONG when RSI(14) crosses above 60 and the close is above VWAP; SHORT when RSI crosses below 40 and
the close is below VWAP. VWAP anchor: 1-hour = UTC day (as live); 4-hour = UTC day and UTC week (both shown).
Entry: a stop order beyond the signal candle (its high / low), valid for the next 3 bars; cancelled if the other end breaks first;
a bar touching both counts as filled then stopped.
Exits:
  LIVE  stop at the other end of the signal candle; half off at 1R and the rest's stop to entry; the rest out on a close beyond the 5-EMA
        (no end-of-day flat on these bars)
  RSI   stop at the other end of the signal candle; out when RSI crosses back (long: below 40 / short: above 60), at that close
Cost 0.15% a round trip (CoinDCX taker 0.059% a side + slippage). Returns at 1x of the coin, compounded per trade.
Data: Binance public 1-hour klines (data.binance.vision), BTCUSDT / ETHUSDT, Jan 2020 -> now; 4-hour built from them.
Periods: whole, 2020-24, 2025-26, last 12 months. Long only and long + short. Prints R| lines."""
import io
import urllib.request
import zipfile
from datetime import date, timedelta

import numpy as np
import pandas as pd

COST = 0.0015


def load(sym):
    frames = []; today = date.today(); d = date(2020, 1, 1)
    urls = []
    while d < today.replace(day=1):
        urls.append(f"https://data.binance.vision/data/spot/monthly/klines/{sym}/1h/{sym}-1h-{d:%Y-%m}.zip")
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    d = today.replace(day=1)
    while d < today:
        urls.append(f"https://data.binance.vision/data/spot/daily/klines/{sym}/1h/{sym}-1h-{d:%Y-%m-%d}.zip"); d += timedelta(days=1)
    for u in urls:
        try:
            raw = urllib.request.urlopen(u, timeout=60).read()
            z = zipfile.ZipFile(io.BytesIO(raw)); f = z.open(z.namelist()[0])
            frames.append(pd.read_csv(f, header=None, usecols=[0, 1, 2, 3, 4, 5]))
        except Exception as ex:  # noqa: BLE001
            print(f"R| skip {u.rsplit('/', 1)[-1]} ({str(ex)[:40]})", flush=True)
    x = pd.concat(frames); x.columns = ["t", "o", "h", "l", "c", "v"]
    t = x.t.astype("int64"); t = np.where(t > 1e14, t // 1000, t)
    x.index = pd.to_datetime(t, unit="ms"); x = x.drop(columns="t").astype(float)
    return x[~x.index.duplicated()].sort_index()


def rsi(c, n=14):
    d = np.diff(c, prepend=c[0]); up = np.where(d > 0, d, 0.0); dn = np.where(d < 0, -d, 0.0)
    au = pd.Series(up).ewm(alpha=1 / n, adjust=False).mean().to_numpy(); ad = pd.Series(dn).ewm(alpha=1 / n, adjust=False).mean().to_numpy()
    return 100 - 100 / (1 + au / np.maximum(ad, 1e-12))


def trades(x, anchor, exitm, both):
    o, h, l, c, v = (x[k].to_numpy() for k in ("o", "h", "l", "c", "v")); n = len(c)
    key = x.index.normalize() if anchor == "day" else x.index.to_period("W").start_time
    tp = (h + l + c) / 3
    vw = (pd.Series(tp * v).groupby(key).cumsum() / pd.Series(v).groupby(key).cumsum().replace(0, np.nan)).to_numpy()
    em5 = pd.Series(c).ewm(span=5, adjust=False).mean().to_numpy(); r = rsi(c)
    out = []; i = 30
    while i < n - 1:
        side = 0
        if r[i - 1] <= 60 < r[i] and c[i] > vw[i]:
            side = 1
        elif both and r[i - 1] >= 40 > r[i] and c[i] < vw[i]:
            side = -1
        if not side:
            i += 1; continue
        trig, opp = (h[i], l[i]) if side > 0 else (l[i], h[i])
        e = f = None
        for k in range(i + 1, min(n - 1, i + 3) + 1):
            hit = (side > 0 and h[k] > trig) or (side < 0 and l[k] < trig)
            brk = (side > 0 and l[k] < opp) or (side < 0 and h[k] > opp)
            if brk and not hit:
                break
            if hit:
                e = max(trig, o[k]) if side > 0 else min(trig, o[k]); f = k; break
        if e is None:
            i += 1; continue
        risk = abs(e - opp)
        if risk <= e * 0.0005:
            i += 1; continue
        sl = opp; half = None; px = None; xk = n - 1
        if (side > 0 and l[f] <= sl) or (side < 0 and h[f] >= sl):
            px, xk = sl, f
        else:
            for k in range(f + 1, n):
                st = e if (exitm == "LIVE" and half is not None) else sl
                if (side > 0 and l[k] <= st) or (side < 0 and h[k] >= st):
                    px = min(o[k], st) if side > 0 else max(o[k], st); xk = k; break
                if exitm == "LIVE":
                    if half is None and ((side > 0 and h[k] >= e + risk) or (side < 0 and l[k] <= e - risk)):
                        half = max(o[k], e + risk) if side > 0 else min(o[k], e - risk)
                    if (side > 0 and c[k] < em5[k]) or (side < 0 and c[k] > em5[k]):
                        px = c[k]; xk = k; break
                else:
                    if (side > 0 and r[k - 1] >= 40 > r[k]) or (side < 0 and r[k - 1] <= 60 < r[k]):
                        px = c[k]; xk = k; break
            if px is None:
                px = c[-1]
        blend = (half + px) / 2 if half is not None else px
        pct = side * (blend / e - 1) - COST
        out.append(dict(t=x.index[f], xt=x.index[xk], side=side, pct=pct, R=pct * e / risk, risk_pct=risk / e * 100))
        i = xk + 1
    return pd.DataFrame(out)


def row(T, a, b, lab):
    Z = T[(T.xt >= a) & (T.xt < b)]
    if not len(Z):
        return f"{lab} n 0"
    eq = (1 + Z.pct).cumprod(); dd = (eq / eq.cummax() - 1).min() * 100
    yrs = max(0.25, (b - a).days / 365.25); cg = (eq.iloc[-1] ** (1 / yrs) - 1) * 100 if eq.iloc[-1] > 0 else -100
    return (f"{lab} {cg:+6.1f}%/yr fall {dd:6.1f}% | {len(Z):4} trades ({len(Z) / max(1, (b - a).days) * 30:4.1f}/month) won {(Z.pct > 0).mean() * 100:3.0f}% "
            f"avg {Z.R.mean():+.2f}R | stop {Z.risk_pct.median():.1f}% of price")


def main():
    for sym in ("BTCUSDT", "ETHUSDT"):
        h1 = load(sym)
        h4 = h1.resample("4h").agg({"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"}).dropna()
        a0, end = h1.index[0], h1.index[-1] + pd.Timedelta(hours=1)
        hold = (h1.c.iloc[-1] / h1.c.iloc[0] - 1) * 100
        print(f"R| ===== {sym}: {a0:%Y-%m-%d} -> {end:%Y-%m-%d}, hold {hold:+.0f}% total", flush=True)
        for tf, x, anchors in (("1-hour", h1, ("day",)), ("4-hour", h4, ("day", "week"))):
            for anc in anchors:
                for ex in ("LIVE", "RSI"):
                    for both in (False, True):
                        T = trades(x, anc, ex, both)
                        if not len(T):
                            continue
                        tag = f"{tf} VWAP {anc:4} exit {ex:4} {'long+short' if both else 'long only '}"
                        print(f"R| {tag} whole  : {row(T, a0, end, '')}", flush=True)
                        print(f"R| {tag} 2020-24: {row(T, a0, pd.Timestamp('2025-01-01'), '')}", flush=True)
                        print(f"R| {tag} 2025-26: {row(T, pd.Timestamp('2025-01-01'), end, '')}", flush=True)
                        print(f"R| {tag} last 12m: {row(T, end - pd.DateOffset(years=1), end, '')}", flush=True)


if __name__ == "__main__":
    main()
