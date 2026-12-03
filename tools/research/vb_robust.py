"""Volatility breakout robustness (4 Dec 2026, Amritpal "Yes" to checking it before any paper bot). Base rule from short_tf_crypto.py:
each day buy when price rises above the day's open + K x the previous day's range, sell at the next day's open, long only, 1x.
Checks:
  1. K 0.5 ... 1.0 (is 0.7 a lucky peak or part of a smooth slope?)
  2. day start 00 / 04 / 08 / 12 / 16 / 20 UTC (is 00:00 UTC special?)
  3. an intraday stop at the day's open (exit there if it falls back) vs none
  4. other coins: SOL, BNB, XRP, DOGE (Binance spot 1-hour, from 2021)
  5. BTC / ETH on CoinDCX's own futures candles (2022+) at 0.15% a round trip (0.05% taker x 2 + GST + slip)
Costs 0.10% / 0.20% on Binance data. Periods newest first. Prints R| lines."""
import os
import sys
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scalp_crypto as SC  # noqa: E402
import short_tf_crypto as ST  # noqa: E402


def vb(x, K, start_h=0, stop=False, ma=False):
    """x: 1-hour o/h/l/c. Days begin at start_h UTC."""
    off = pd.Timedelta(hours=start_h)
    d = x.resample("24h", offset=off).agg(dict(o="first", h="max", l="min", c="last")).dropna()
    rng = (d.h - d.l).shift(1); ma5 = d.c.rolling(5).mean().shift(1); pc = d.c.shift(1)
    o_, h_, l_, c_ = (x[k].to_numpy() for k in "ohlc"); t_ = x.index
    pos = np.searchsorted(t_, d.index)
    rows = []
    for i in range(6, len(d) - 1):
        trig = d.o.iloc[i] + K * rng.iloc[i]
        if not np.isfinite(trig) or d.h.iloc[i] < trig or (ma and not pc.iloc[i] > ma5.iloc[i]):
            continue
        a, b = pos[i], pos[i + 1]
        j = next((k for k in range(a, b) if h_[k] >= trig), None)
        if j is None:
            continue
        e = max(trig, o_[j]) * 1.0002; out = d.o.iloc[i + 1]
        if stop:
            st = d.o.iloc[i]
            for k in range(j + 1, b):
                if l_[k] <= st:
                    out = min(o_[k], st); break
        rows.append(dict(entry=t_[j], exit=d.index[i + 1], ret=out / e - 1))
    return pd.DataFrame(rows)


def line(T, x0, x1, label, costs=(0.0010, 0.0020)):
    for cost in costs:
        parts = []
        for per, a in (("last 12m", x1 - pd.DateOffset(years=1)), ("2025-26", pd.Timestamp("2025-01-01")), ("2023-26", pd.Timestamp("2023-01-01")), ("all", x0)):
            Z = T[T.entry >= a] if len(T) else T
            if not len(Z):
                parts.append(f"{per}: -"); continue
            r = Z.ret - cost; eq = (1 + r).cumprod(); yrs = max((x1 - max(a, x0)).days / 365.25, 0.25)
            parts.append(f"{per}: CAGR {(eq.iloc[-1] ** (1 / yrs) - 1) * 100:+.1f}% DD {(eq / eq.cummax().clip(lower=1) - 1).min() * 100:.0f}% ({len(Z)} tr, avg {r.mean() * 100:+.2f}%)")
        print(f"R| {label} | cost {cost * 100:.2f}% | " + " | ".join(parts), flush=True)


def main():
    for sym in ("BTCUSDT", "ETHUSDT"):
        x = SC.load(sym, "1h", date(2020, 1, 1)); x0, x1 = x.index[0], x.index[-1]
        print(f"R| ===== {sym} Binance 1-hour {x0:%Y-%m-%d} -> {x1:%Y-%m-%d}", flush=True)
        for K in (0.5, 0.6, 0.7, 0.8, 0.9, 1.0):
            line(vb(x, K), x0, x1, f"{sym} K{K}", costs=(0.0010,))
        for h in (0, 4, 8, 12, 16, 20):
            line(vb(x, 0.7, h), x0, x1, f"{sym} K0.7 day from {h:02d} UTC", costs=(0.0010,))
        line(vb(x, 0.7, 0, True), x0, x1, f"{sym} K0.7 + stop at the day's open")
        line(vb(x, 0.8, 0, True), x0, x1, f"{sym} K0.8 + stop at the day's open")
    for sym in ("SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"):
        x = SC.load(sym, "1h", date(2021, 1, 1)); x0, x1 = x.index[0], x.index[-1]
        ST.hold(x, sym)
        for K in (0.5, 0.7, 0.9):
            line(vb(x, K), x0, x1, f"{sym} K{K}")
    try:
        import ut_bot_crypto as u
        for coin, pair in u.ct.PAIRS.items():
            d1 = u.fetch(pair, "1D", u.NOW - 2000 * 86400, 400)
            h1 = u.fetch(pair, "60", int(d1.index[0].timestamp()), 20)
            h1 = h1[(h1.High >= h1.Low) & (h1.Low > 0)].rename(columns=dict(Open="o", High="h", Low="l", Close="c"))[["o", "h", "l", "c"]]
            h1 = h1[~h1.index.duplicated()].sort_index()
            if getattr(h1.index, "tz", None) is not None:
                h1.index = h1.index.tz_localize(None)
            x0, x1 = h1.index[0], h1.index[-1]
            print(f"R| ===== {coin} CoinDCX futures 1-hour {x0:%Y-%m-%d} -> {x1:%Y-%m-%d} ({len(h1)} bars)", flush=True)
            for K in (0.6, 0.7, 0.8):
                line(vb(h1, K), x0, x1, f"{coin} CoinDCX K{K}", costs=(0.0015,))
            line(vb(h1, 0.7, 0, True), x0, x1, f"{coin} CoinDCX K0.7 + stop", costs=(0.0015,))
    except Exception as ex:  # noqa: BLE001
        print(f"R| CoinDCX part failed: {str(ex)[:200]}", flush=True)


if __name__ == "__main__":
    main()
