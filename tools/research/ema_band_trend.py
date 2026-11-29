"""21-EMA high / low band + 8-EMA trigger on NSE stocks that BREAK OUT IN A TREND (29 Nov 2026, Amritpal: "Ema one can't we keep on the
stocks that breakout with trend"), after claude/ema21-band-8ema-sensex-pilot.md.
Trend at the signal bar: close > SMA50 > SMA200 and SMA200 rising over 21 bars (weekly: 10 / 40-week, rising over 4 weeks).
Breakout: a close at a 52-week CLOSING high (252 days / 52 weeks) on the signal bar or in the 5 bars before it.
Variants: all / trend / trend + breakout / trend + breakout + Strength >= 80 / breakout only.
(Strength score part as below.)
Strength score (tools/strength_scan.py): percentile rank 1-99 of 0.4 x 3-month + 0.2 x 6m + 0.2 x 9m + 0.2 x 12m return across liquid
stocks (20-day value >= Rs 2 cr, price >= 50), rebuilt at every weekly close; a signal uses the score of the last weekly close at or
before it. Variants: all / Strength >= 80 / >= 90 / >= 80 and within 5% of ATH. The 10-slot portfolio takes the HIGHEST Strength first
on the same day (instead of first-come).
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
FILTERS = [("all", 0, 0, 0), ("trend", 1, 0, 0), ("trend+BO", 1, 1, 0), ("trend+BO+S80", 1, 1, 80), ("BO only", 0, 1, 0)]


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
    wk = minbars < 200
    a, b, r, H = (10, 40, 4, 52) if wk else (50, 200, 21, 252)
    s1 = x.C.rolling(a).mean().to_numpy(); s2 = x.C.rolling(b).mean().to_numpy()
    s2r = np.r_[np.full(r, np.nan), s2[:-r]]
    trend = (c > s1) & (s1 > s2) & (s2 > s2r)
    hi = x.C.rolling(H).max().to_numpy()
    newhi = pd.Series(c >= hi).rolling(6, min_periods=1).max().to_numpy() > 0
    out = []; pos = None
    for i in range(30, n - 1):
        if pos is not None:
            if c[i] < L[i]:
                out.append(pos + (D[i + 1], o[i + 1] / pos[1] - 1 - COST)); pos = None
            continue
        if D[i] < START or not (F[i - 1] <= U[i - 1] and F[i] > U[i]) or c[i] < L[i] or not val[i] >= MINV:
            continue
        near = (1 if trend[i] else 0) + (2 if newhi[i] else 0)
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
    T = T.sort_values(["ed", "score", "val"], ascending=[True, False, False])
    eq = 1.0; free = slots; held = []; curve = []
    ev = sorted([(r.ed, 1, k) for k, r in T.iterrows()] + [(r.xd, 0 if r.xd > r.ed else 2, k) for k, r in T.iterrows()], key=lambda z: (z[0], z[1]))
    taken = set()
    for d, kind, k in ev:
        if kind != 1 and k in taken:          # 29 Nov 2026: a same-day exit (kind 2) is processed after its entry
            stake = T.at[k, "stake"]; eq += stake * T.at[k, "ret"]; free += 1; curve.append((d, eq))
        elif kind == 1 and free > 0:
            T.loc[k, "stake"] = eq / slots; taken.add(k); free -= 1
    if not curve:
        return 0, 0, 0
    s = pd.Series([v for _, v in curve], index=[d for d, _ in curve])
    yrs = (s.index[-1] - START).days / 365.25
    dd = (s / s.cummax() - 1).min() * 100
    return (s.iloc[-1] ** (1 / yrs) - 1) * 100, dd, len(taken)


def strength(data):
    """weekly Strength score per stock (DataFrame weeks x stocks, 1-99, NaN = not liquid / no history)."""
    comp, liq = {}, {}
    for sym, x in data.items():
        w = x.C.resample("W-FRI").last().dropna()
        r = lambda k: w / w.shift(k) - 1  # noqa: E731
        r6 = r(26); r9 = r(39).fillna(r6); r12 = r(52).fillna(r6)
        comp[sym] = 0.4 * r(13) + 0.2 * r6 + 0.2 * r9 + 0.2 * r12
        v = (x.C * x.V).rolling(20).mean().resample("W-FRI").last()
        liq[sym] = (v >= MINV) & (w >= 50)
    C = pd.DataFrame(comp); Lq = pd.DataFrame(liq).reindex(C.index).fillna(False)
    C = C.where(Lq.astype(bool))
    return (C.rank(axis=1, pct=True) * 98 + 1).round()


def main():
    data = load()
    S = strength(data)
    print(f"R| Strength score rebuilt: {S.shape[0]} weeks x {S.shape[1]} stocks, median {int(S.notna().sum(axis=1).median())} ranked a week", flush=True)
    for tf in ("daily", "weekly"):
        rows = []; opens = []
        for sym, x in data.items():
            x = x.copy(); x["VAL"] = (x.C * x.V).rolling(20).mean()
            if tf == "weekly":
                x = x.resample("W-FRI").agg({"O": "first", "H": "max", "L": "min", "C": "last", "V": "sum", "VAL": "last"}).dropna()
            tr, op = trades(x, 500 if tf == "daily" else 104)
            sc = S[sym].dropna() if sym in S else pd.Series(dtype=float)
            def score_at(d):          # signal bar = the bar before entry; last weekly score at or before it
                if not len(sc):
                    return 0.0
                k = sc.index.searchsorted(d - pd.Timedelta(days=1), side="right") - 1
                return float(sc.iloc[k]) if k >= 0 else 0.0
            rows += [(sym, *t, score_at(t[0])) for t in tr]
            if op:
                opens.append((sym, *op, score_at(op[0])))
        T = pd.DataFrame(rows, columns=["sym", "ed", "entry", "near", "val", "xd", "ret", "score"])
        print(f"R| ===== {tf}: {len(data)} stocks, trades from 2007, cost 0.4%", flush=True)
        for nm, tr_, bo_, smin in FILTERS:
            f = T.near.astype(int)
            Z = T[((f & 1) >= tr_) & (((f & 2) > 0) | (bo_ == 0)) & (T.score >= smin)]
            cg, dd, nt = portfolio(Z.copy())
            print(f"R| {nm:8} {per_trade(Z)}", flush=True)
            print(f"R| {nm:8} 10-slot portfolio: CAGR {cg:+.1f}%  worst fall (closed trades) {dd:.1f}%  trades taken {nt}", flush=True)
        O = pd.DataFrame(opens, columns=["sym", "ed", "entry", "near", "val", "xd", "ret", "score"])
        O = O[O.near.astype(int) == 3].sort_values(["ed", "score"], ascending=False)
        print(f"R| open now, entered as trend + breakout ({tf}): " + ", ".join(f"{r.sym} S{r.score:.0f} since {r.ed:%d %b %Y} {r.ret * 100:+.1f}%" for r in O.head(15).itertuples()), flush=True)


if __name__ == "__main__":
    main()
