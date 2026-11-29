"""UT Bot (HPotter's ATR trailing stop, TradingView "UT Bot" v4) on CoinDCX BTC / ETH futures (29 Nov 2026, Amritpal: "check UT bot 2, 1
settings on crypto").
Indicator exactly as the Pine script: src = close, nLoss = key * ATR(period) (Pine atr = RMA of true range; period 1 = the bar's true range),
trailing stop ratchets while close stays on one side, flips when close crosses it. Buy = close crosses above the stop, sell = below.
Trading: the signal is known at the bar's close; the bot fills at the NEXT bar's open (also shown: fill at the signal bar's close, the
TradingView-chart view). Both sides = always in, stop and reverse; buy only = long on buy, flat on sell. 1x on contract value, compounded.
Cost 0.15% a round trip (CoinDCX taker 0.059% a side + slippage); a reversal pays two sides.
Data: CoinDCX public candles - daily (BTC from 2021-09, ETH 2022-07), 1-hour (grouped to 4-hour too), 5-minute for the last 365 days
(grouped to 15-minute). Main setting key 2 / ATR 1; key 1-3 x ATR 1 / 10 for context. Prints R| lines."""
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); T0 = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(T0, "live_server"))
import crypto_tb as ct  # noqa: E402

D = ct.DCX("/nonexistent")
NOW = int(time.time())
SIDE_COST = 0.00075
SETS = [(2, 1), (1, 1), (3, 1), (1, 10), (2, 10), (3, 10)]


def fetch(pair, res, start, step_days):
    rows = []; t = start
    while t < NOW:
        t1 = min(NOW, t + step_days * 86400)
        for k in range(4):
            try:
                rows += D.candles(pair, res, t, t1); break
            except Exception:  # noqa: BLE001
                time.sleep(3)
        t = t1; time.sleep(0.15)
    df = pd.DataFrame(sorted(set(rows)), columns=["t", "Open", "High", "Low", "Close"])
    df.index = pd.to_datetime(df.t, unit="s"); return df.drop(columns="t")


def group(df, rule):
    return df.resample(rule, label="left", closed="left").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()


def ut(df, key, per):
    c = df.Close.to_numpy(float); h = df.High.to_numpy(float); l = df.Low.to_numpy(float); n = len(c)
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc))); tr[0] = h[0] - l[0]
    atr = np.empty(n); atr[0] = tr[0]
    for i in range(1, n):
        atr[i] = (atr[i - 1] * (per - 1) + tr[i]) / per          # Pine RMA (seeded with the first value; warm-up is dropped below)
    stop = np.zeros(n); sig = np.zeros(n, int)
    for i in range(n):
        nl = key * atr[i]; p = stop[i - 1] if i else 0.0; c1 = c[i - 1] if i else 0.0
        if c[i] > p and c1 > p:
            stop[i] = max(p, c[i] - nl)
        elif c[i] < p and c1 < p:
            stop[i] = min(p, c[i] + nl)
        else:
            stop[i] = c[i] - nl if c[i] > p else c[i] + nl
        # Pine: buy = crossover(src, stop), sell = crossunder(src, stop)
        if i and c1 <= stop[i - 1] and c[i] > stop[i]:
            sig[i] = 1
        elif i and c1 >= stop[i - 1] and c[i] < stop[i]:
            sig[i] = -1
    return sig


def trade(df, sig, both, fill="next", warm=50):
    o = df.Open.to_numpy(float); c = df.Close.to_numpy(float); idx = df.index; n = len(c)
    pos, ent, ed = 0, 0.0, None; tr = []
    for i in range(warm, n):
        s = sig[i]
        if not s:
            continue
        j = i + 1 if fill == "next" else i
        if j >= n:
            break
        px = o[j] if fill == "next" else c[i]
        want = s if both else (1 if s > 0 else 0)
        if want == pos:
            continue
        if pos:
            tr.append((ed, idx[j], pos * (px / ent - 1) - 2 * SIDE_COST))
            pos = 0
        if want:
            pos, ent, ed = want, px, idx[j]
    op = (ed, pos * (c[-1] / ent - 1)) if pos else None
    return tr, op


def stats(tr, op, df, warm=50):
    r = pd.Series([t[2] for t in tr], index=pd.to_datetime([t[1] for t in tr]))
    if op:
        r = pd.concat([r, pd.Series([op[1]], index=[df.index[-1]])])
    eq = (1 + r).cumprod() if len(r) else pd.Series([1.0])
    dd = (eq / eq.cummax() - 1).min() * 100
    yrs = max(0.25, (df.index[-1] - df.index[warm]).days / 365.25)
    tot = (eq.iloc[-1] - 1) * 100
    cagr = (eq.iloc[-1] ** (1 / yrs) - 1) * 100 if eq.iloc[-1] > 0 else -100
    by = {y: round((np.prod(1 + g) - 1) * 100, 1) for y, g in r.groupby(r.index.year)} if len(r) else {}
    last12 = r[r.index > df.index[-1] - pd.DateOffset(years=1)]
    win = (np.array([t[2] for t in tr]) > 0).mean() * 100 if tr else 0
    return dict(n=len(tr), win=round(win), tot=round(tot, 1), cagr=round(cagr, 1), dd=round(dd, 1), y1=round((np.prod(1 + last12) - 1) * 100, 1), by=by)


def main():
    for coin, pair in ct.PAIRS.items():
        d1 = fetch(pair, "1D", NOW - 2000 * 86400, 400)
        h1 = fetch(pair, "60", int(d1.index[0].timestamp()), 20)
        m5 = fetch(pair, "5", NOW - 366 * 86400, 2)
        frames = [("daily", d1), ("4-hour", group(h1, "4h")), ("1-hour", h1), ("15-min", group(m5, "15min"))]
        for tf, df in frames:
            df = df[(df.High >= df.Low) & (df.Low > 0)]
            bh = (df.Close.iloc[-1] / df.Close.iloc[50] - 1) * 100
            b12 = df[df.index > df.index[-1] - pd.DateOffset(years=1)]
            bh12 = (b12.Close.iloc[-1] / b12.Close.iloc[0] - 1) * 100
            print(f"R| ===== {coin} {tf}: {len(df)} bars {df.index[50]:%Y-%m-%d} -> {df.index[-1]:%Y-%m-%d}; buy & hold {bh:+.0f}% (last 12 months {bh12:+.0f}%)", flush=True)
            for key, per in SETS:
                sig = ut(df, key, per)
                for both in (True, False):
                    for fill in (("next", "close") if (key, per) == (2, 1) else ("next",)):
                        tr, op = trade(df, sig, both, fill)
                        S = stats(tr, op, df)
                        tag = f"key {key} ATR {per:<2} {'both' if both else 'buy '} fill {fill:5}"
                        yrs = " ".join(f"{y}:{v:+.0f}" for y, v in S["by"].items())
                        print(f"R| {tag}: total {S['tot']:+8.1f}%  CAGR {S['cagr']:+6.1f}%  worst fall {S['dd']:6.1f}%  last 12m {S['y1']:+6.1f}%  "
                              f"trades {S['n']:4}  won {S['win']:2}%  | {yrs}", flush=True)


if __name__ == "__main__":
    main()
