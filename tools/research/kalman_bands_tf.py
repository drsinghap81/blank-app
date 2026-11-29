"""Kalman Breakout Bands on 1-hour / 4-hour / daily CoinDCX BTC / ETH bars (29 Nov 2026, Amritpal: "Have you tested on 1H hours or 4H").
Same rules and settings as kalman_bands_test.py (the script as written: Kalman Q 0.02 / 0.001, R 200; bands +/- 2.6 x SMA100 MAE;
stop low - 3 x ATR(100) trailing; signal at the close, entry next open). All lookbacks are in BARS of that timeframe, as the script
would run on a 1-hour or 4-hour chart. Long only and long + short. Cost 0.15% a round trip. CoinDCX futures candles: hourly from 2022
(4-hour built from them), daily from 2021/22. Periods: whole, 2025-26 (bear test), last 12 months. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kalman_bands_test as K  # noqa: E402
import ut_bot_crypto as u  # noqa: E402


def stats(tr, a, b):
    r = np.array([t[4] for t in tr if a <= t[3] < b])
    if not len(r):
        return "no trades"
    eq = np.cumprod(1 + r); pk = np.maximum.accumulate(np.r_[1, eq])[1:]; dd = (eq / pk - 1).min() * 100
    yrs = max(0.25, (b - a).days / 365.25)
    cg = (eq[-1] ** (1 / yrs) - 1) * 100 if eq[-1] > 0 else -100
    return f"{cg:+6.1f}%/yr  total {(eq[-1] - 1) * 100:+7.1f}%  fall {dd:6.1f}%  {len(r):3} trades  won {(r > 0).mean() * 100:3.0f}%"


def main():
    for coin, pair in u.ct.PAIRS.items():
        d1 = u.fetch(pair, "1D", u.NOW - 2000 * 86400, 400)
        h1 = u.fetch(pair, "60", int(d1.index[0].timestamp()), 20)
        for tf, df in (("1-hour", h1), ("4-hour", u.group(h1, "4h")), ("daily", d1)):
            df = df[(df.High >= df.Low) & (df.Low > 0)]
            o, h, l, c = (df[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))
            s0 = df.index[min(len(df) - 1, 220)]; end = df.index[-1] + pd.Timedelta(days=1)
            hold = (df.Close.iloc[-1] / df.Close[df.index >= s0].iloc[0] - 1) * 100
            print(f"R| ===== {coin} {tf}: {len(df)} bars, trades from {s0:%Y-%m-%d} (hold {hold:+.0f}% since then)", flush=True)
            for both in (False, True):
                tr = K.sim(o, h, l, c, df.index, both, False, 0.0015, s0)
                lab = "long+short" if both else "long only "
                print(f"R|   {lab} whole : {stats(tr, s0, end)}", flush=True)
                print(f"R|   {lab} 2025-26: {stats(tr, pd.Timestamp('2025-01-01'), end)}", flush=True)
                print(f"R|   {lab} last 12m: {stats(tr, df.index[-1] - pd.DateOffset(years=1), end)}", flush=True)


if __name__ == "__main__":
    main()
