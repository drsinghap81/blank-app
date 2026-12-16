"""Edge Scout 17 Dec 2026, P3: 4-hour Supertrend with a daily EMA50 filter on crypto (GitHub candidate 1: idea only from
byttrade-org/free-crypto-trading-bot; our own code; their code not run or copied). Public idea.

Data: Binance spot 1-hour klines (data.binance.vision) -> 4-hour bars aligned to 00:00 UTC. BTC, ETH (main); SOL, BNB, XRP (check).
Supertrend: TradingView formula (hl2, ATR = RMA(true range, 10)), multiplier m = 2 / 3 / 4.
Daily filter: the last COMPLETED UTC day's close vs its EMA50 (no look-ahead: a 4h bar on day D uses day D-1).
Wanted position at each 4h close: LONG if Supertrend is up and the filter is up; SHORT (both-sides mode) if Supertrend is down and
the filter is down; otherwise flat. Changes fill at the next 4h open. Modes: long only, both sides. Baseline 1: the same Supertrend
without the filter. Baseline 2: buy and hold. Baseline 3: the train pick's trades shuffled to random start times (same count,
durations and sides; 100 seeds). Costs per round trip 0.15% (CoinDCX) and 0.30%. 1x, compounded.
Train 2018-2022 (SOL from Aug 2020), test 2023 ->, last 12 months. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import date  # noqa: E402

import scalp_crypto as SC  # noqa: E402

PILOT = os.environ.get("PILOT") == "1"


def st_dir(x, m, n=10):
    h, l, c = x.h.to_numpy(), x.l.to_numpy(), x.c.to_numpy()
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    atr = pd.Series(tr).ewm(alpha=1 / n, adjust=False).mean().to_numpy()
    hl2 = (h + l) / 2; ub = hl2 + m * atr; lb = hl2 - m * atr
    fu, fl = ub.copy(), lb.copy(); d = np.ones(len(c), dtype=int)
    for i in range(1, len(c)):
        fu[i] = ub[i] if (ub[i] < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lb[i] if (lb[i] > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
        if d[i - 1] == -1 and c[i] > fu[i - 1]:
            d[i] = 1
        elif d[i - 1] == 1 and c[i] < fl[i - 1]:
            d[i] = -1
        else:
            d[i] = d[i - 1]
    d[:n] = 0
    return d


def trades_from(want, x):
    """want[i] decided at close i -> held from open i+1."""
    o = x.o.to_numpy(); idx = x.index; out = []; cur = 0; e = None
    for i in range(len(want) - 1):
        w = want[i]
        if w != cur:
            if cur != 0:
                out.append((idx[e], idx[i + 1], cur, cur * (o[i + 1] / o[e] - 1), i + 1 - e))
            cur = w; e = i + 1 if w != 0 else None
    if cur != 0:
        out.append((idx[e], idx[-1], cur, cur * (x.c.iloc[-1] / o[e] - 1), len(idx) - 1 - e))
    return pd.DataFrame(out, columns=["entry", "exit", "side", "g", "bars"])


def st(T, cost, a, b):
    Z = T[(T.entry >= a) & (T.entry < b)]
    if not len(Z):
        return None
    r = Z.g - cost; eq = (1 + r).cumprod(); yrs = max((b - a).days, 180) / 365.25
    cagr = eq.iloc[-1] ** (1 / yrs) - 1; dd = (eq / eq.cummax().clip(lower=1) - 1).min()
    run = mx = 0
    for v in r:
        run = run + 1 if v < 0 else 0; mx = max(mx, run)
    return dict(n=len(Z), win=(r > 0).mean(), avg=r.mean(), cagr=cagr, dd=dd, rdd=cagr / abs(dd) if dd < 0 else np.nan, run=mx, tot=eq.iloc[-1] - 1)


def fmt(s):
    if s is None:
        return "-"
    return f"{s['n']} tr win {s['win'] * 100:.0f}% avg {s['avg'] * 100:+.2f}% CAGR {s['cagr'] * 100:+.1f}% DD {s['dd'] * 100:.0f}% r/dd {s['rdd']:.2f} run {s['run']}"


def main():
    coins = ["BTCUSDT", "ETHUSDT"] if PILOT else ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
    if os.environ.get("ST_COINS"):
        coins = os.environ["ST_COINS"].split(",")
    mults = [float(v) for v in os.environ.get("ST_MULTS", "2,3,4").split(",")]
    start = date(2022, 1, 1) if PILOT else date(2018, 1, 1)
    picks = {}
    for sym in coins:
        x1 = SC.load(sym, "1h", start)
        x = x1.resample("4h", origin="epoch").agg({"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"}).dropna()
        dly = x1.c.resample("1D").last().dropna(); ema = dly.ewm(span=50, adjust=False).mean()
        fup = (dly > ema).shift(1)                                  # last completed day
        f = fup.reindex(x.index.normalize()).fillna(False).astype(bool).to_numpy()
        end = x.index[-1]; first = x.index[0]
        P = {"train 2018-22": (max(first, pd.Timestamp("2018-03-01")), pd.Timestamp("2023-01-01")),
             "test 2023+": (pd.Timestamp("2023-01-01"), end), "last 12m": (end - pd.DateOffset(years=1), end)}
        for per, (a, b) in P.items():
            z = x.c[(x.index >= a) & (x.index < b)]
            if len(z) > 10:
                yrs = max((b - a).days, 180) / 365.25; c_ = (z.iloc[-1] / z.iloc[0]) ** (1 / yrs) - 1; dd = (z / z.cummax() - 1).min()
                print(f"R| {sym} HOLD {per}: CAGR {c_ * 100:+.1f}% DD {dd * 100:.0f}% r/dd {c_ / abs(dd):.2f}", flush=True)
        for m in mults:
            d = st_dir(x, m)
            for mode in ("long", "both"):
                for filt in (True, False):
                    if mode == "long":
                        want = np.where((d == 1) & (f if filt else True), 1, 0)
                    else:
                        want = np.where((d == 1) & (f if filt else True), 1, np.where((d == -1) & (~f if filt else True), -1, 0))
                    T = trades_from(want, x)
                    for cost in (0.0015, 0.003):
                        res = {per: st(T, cost, a, b) for per, (a, b) in P.items()}
                        lab = f"{sym} ST m{m} {mode}{' +EMA50' if filt else ' nofilter'} cost {cost * 100:.2f}%"
                        yrs = ""
                        if cost == 0.0015:
                            yrs = " | years " + " ".join(f"{y}:{((1 + T[T.entry.dt.year == y].g - cost).prod() - 1) * 100:+.0f}" for y in sorted(set(T.entry.dt.year), reverse=True))
                            picks[(sym, m, mode, filt)] = (T, P, x)
                        print(f"R| {lab} | " + " | ".join(f"{per}: {fmt(v)}" for per, v in res.items()) + yrs, flush=True)
    # train pick across BTC + ETH (average train r/dd, filtered versions, cost 0.15%)
    sc = {}
    for (sym, m, mode, filt), (T, P, x) in picks.items():
        if sym in ("BTCUSDT", "ETHUSDT") and filt:
            a, b = P["train 2018-22"]; s = st(T, 0.0015, a, b)
            sc.setdefault((m, mode), []).append(s["rdd"] if s else -9)
    (m, mode), v = max(sc.items(), key=lambda kv: np.mean(kv[1]))
    print(f"R| TRAIN PICK (BTC+ETH avg train r/dd {np.mean(v):.2f}): m{m} {mode} +EMA50", flush=True)
    rs = np.random.default_rng(11)
    for sym in ("BTCUSDT", "ETHUSDT"):
        T, P, x = picks[(sym, m, mode, True)]; o = x.o.to_numpy(); n = len(x)
        for per in ("test 2023+", "last 12m"):
            a, b = P[per]; Z = T[(T.entry >= a) & (T.entry < b)]
            if not len(Z):
                continue
            real = st(T, 0.0015, a, b)["tot"]; pos = np.where((x.index >= a) & (x.index < b))[0]; tots = []
            for _ in range(100):
                rr = [sd * (o[min(e + bars, n - 1)] / o[e] - 1) - 0.0015 for e, bars, sd in zip(rs.choice(pos, len(Z)), Z.bars, Z.side)]
                tots.append(np.prod(1 + np.array(rr)) - 1)
            print(f"R| {sym} random shuffle {per}: rule {real * 100:+.1f}% vs median {np.median(tots) * 100:+.1f}%; beats {np.mean(np.array(tots) < real) * 100:.0f}% of seeds", flush=True)


if __name__ == "__main__":
    main()
