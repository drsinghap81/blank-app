"""21-EMA high / low band + 8-EMA trigger on NSE stocks, only at / near all-time highs (29 Nov 2026, Amritpal: "If I do this only on ath
stocks", after the Sensex pilot claude/ema21-band-8ema-sensex-pilot.md).
Rules: upper = EMA21(high), lower = EMA21(low), fast = EMA8(close). Buy when fast crosses above upper; exit on a close below lower. Long only.
Signal at the close -> fill at the next bar's open. ATH filter at the signal bar: close within X% of the highest close so far
(X = 2 / 5 / 10), needing >= 2 years of history; "all" = no filter (baseline). Liquidity >= Rs 2 cr a day (20-day average).
Daily and weekly (weekly bars from daily; weekly ATH = highest weekly close). Trades from 2007. Cost 0.4% a round trip.
Stats per trade (newest years first), 2021-26, and a 10-slot equal-weight portfolio (signals first-come, most liquid first on a tie;
equity on closed trades). Data: Yahoo daily from 2000, today's NSE list (survivorship bias - compare variants with each other).
PILOT env = 150 stocks. Prints R| lines."""
import os
import sys
import time

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402

COST, MINV, START = 0.004, 2e7, pd.Timestamp("2007-01-01")
FILTERS = [("all", None), ("ATH-10%", 0.10), ("ATH-5%", 0.05), ("ATH-2%", 0.02)]


def load():
    tick = sorted(symbols("NSE").ticker)
    if os.environ.get("PILOT"):
        tick = tick[:150]
    out = {}
    for i in range(0, len(tick), 150):
        ch = tick[i:i + 150]; d = None
        for _ in range(3):
            try:
                d = yf.download(ch, start="2000-01-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
            except Exception as e:  # noqa: BLE001
                print("retry", e); time.sleep(20)
        if d is None or d.empty:
            continue
        for t in ch:
            try:
                x = pd.DataFrame({"O": d["Open"][t], "H": d["High"][t], "L": d["Low"][t], "C": d["Close"][t], "V": d["Volume"][t]}).dropna()
            except Exception:  # noqa: BLE001
                continue
            x = x[(x.C > 0) & (x.O > 0) & (x.H >= x.L)]
            if len(x) < 600:
                continue
            x.index = pd.to_datetime(x.index).tz_localize(None); out[t.replace(".NS", "")] = x
        print("R| loaded", i + len(ch), len(out), flush=True)
    return out


def trades(x, minbars):
    o, h, l, c = (x[k].to_numpy(float) for k in "OHLC"); D = x.index; n = len(c)
    U = x.H.ewm(span=21, adjust=False).mean().to_numpy(); L = x.L.ewm(span=21, adjust=False).mean().to_numpy()
    F = x.C.ewm(span=8, adjust=False).mean().to_numpy()
    val = x.VAL.to_numpy(); mx = np.maximum.accumulate(c)
    out = []; pos = None
    for i in range(30, n - 1):
        if pos is not None:
            if c[i] < L[i]:
                out.append(pos + (D[i + 1], o[i + 1] / pos[1] - 1 - COST)); pos = None
            continue
        if D[i] < START or not (F[i - 1] <= U[i - 1] and F[i] > U[i]) or c[i] < L[i] or not val[i] >= MINV:
            continue
        near = 1 - c[i] / mx[i] if i >= minbars else 9.0
        pos = (D[i + 1], o[i + 1], near, val[i])
    open_ = None
    if pos is not None:
        open_ = pos + (D[-1], c[-1] / pos[1] - 1)
    return out, open_


def per_trade(T):
    if not len(T):
        return "no trades"
    r = T.ret
    yrs = " ".join(f"{y}:{g.mean() * 100:+.1f}%({len(g)})" for y, g in sorted(T.groupby(T.xd.dt.year).ret, reverse=True)[:6])
    r21 = T[T.ed >= "2021-01-01"].ret
    return (f"trades {len(T):5}  won {(r > 0).mean() * 100:3.0f}%  avg {r.mean() * 100:+6.2f}%  median {r.median() * 100:+5.1f}%  "
            f"avg win {r[r > 0].mean() * 100:+5.1f}% avg loss {r[r <= 0].mean() * 100:+5.1f}%  2021-26 avg {r21.mean() * 100:+.2f}% ({len(r21)}) | {yrs}")


def portfolio(T, slots=10):
    if not len(T):
        return 0, 0, 0
    T = T.sort_values(["ed", "val"], ascending=[True, False])
    eq = 1.0; free = slots; held = []; curve = []
    ev = sorted([(r.ed, 1, k) for k, r in T.iterrows()] + [(r.xd, 0 if r.xd > r.ed else 2, k) for k, r in T.iterrows()], key=lambda z: (z[0], z[1]))
    taken = set()
    for d, kind, k in ev:
        if kind != 1 and k in taken:          # 29 Nov 2026: a same-day exit (kind 2) is processed after its entry
            stake = T.at[k, "stake"]; eq += stake * T.at[k, "ret"]; free += 1; curve.append((d, eq))
        elif kind == 1 and free > 0:
            T.at[k, "stake"] = eq / slots; taken.add(k); free -= 1
    if not curve:
        return 0, 0, 0
    s = pd.Series([v for _, v in curve], index=[d for d, _ in curve])
    yrs = (s.index[-1] - START).days / 365.25
    dd = (s / s.cummax() - 1).min() * 100
    return (s.iloc[-1] ** (1 / yrs) - 1) * 100, dd, len(taken)


def main():
    data = load()
    for tf in ("daily", "weekly"):
        rows = []; opens = []
        for sym, x in data.items():
            x = x.copy(); x["VAL"] = (x.C * x.V).rolling(20).mean()
            if tf == "weekly":
                x = x.resample("W-FRI").agg({"O": "first", "H": "max", "L": "min", "C": "last", "V": "sum", "VAL": "last"}).dropna()
            tr, op = trades(x, 500 if tf == "daily" else 104)
            rows += [(sym, *t) for t in tr]
            if op:
                opens.append((sym, *op))
        T = pd.DataFrame(rows, columns=["sym", "ed", "entry", "near", "val", "xd", "ret"])
        print(f"R| ===== {tf}: {len(data)} stocks, trades from 2007, cost 0.4%", flush=True)
        for nm, lim in FILTERS:
            Z = T if lim is None else T[T.near <= lim]
            cg, dd, nt = portfolio(Z.copy())
            print(f"R| {nm:8} {per_trade(Z)}", flush=True)
            print(f"R| {nm:8} 10-slot portfolio: CAGR {cg:+.1f}%  worst fall (closed trades) {dd:.1f}%  trades taken {nt}", flush=True)
        O = pd.DataFrame(opens, columns=["sym", "ed", "entry", "near", "val", "xd", "ret"])
        O = O[O.near <= 0.05].sort_values("ed", ascending=False)
        print(f"R| open now within 5% of ATH ({tf}): " + ", ".join(f"{r.sym} since {r.ed:%d %b %Y} {r.ret * 100:+.1f}%" for r in O.head(15).itertuples()), flush=True)


if __name__ == "__main__":
    main()
