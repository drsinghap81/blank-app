"""Band-walk buy + Supertrend trail as a small swing portfolio (30 Nov 2026, Amritpal: "I want to run it as swing trade may be 2-3 best
at a time").
Trade (bb_walk_trail.py, buy side, ST exit): fresh daily close above the upper band (20, 2), upper band rising, both of the next 2 candles
touch the upper band -> buy at the day-3 open; stop = the signal candle's low (intraday); exit when Supertrend(10, 3) turns red on a
close -> next open; max 120 sessions. NSE stocks >= Rs 10 cr/day, 0.2% cost a round trip, trades from 2008.
Portfolio: N slots (2, 3, 5, 10), equal money per slot from the equity at that time (closed trades), a slot frees on the exit day.
When more signals than free slots on a day, pick the "best" by:
  RS    6-month return (highest)            NEAR  closest to the 52-week high
  TIGHT smallest stop (% from entry)        LIQ   highest traded value
  RAND  random (average of 20 runs)  <- the baseline: does picking matter?
Also with a market filter: only buy when Nifty closes above its 200-day average.
Reports CAGR, worst fall (closed-trade equity), trades taken, win rate - whole 2008-26, 2015-22, 2023-26. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crypto_systems as CS  # noqa: E402
import ema_band_ath as E  # noqa: E402

COST, MAXH, START = 0.002, 120, pd.Timestamp("2008-01-01")


def trades(sym, x):
    o, h, l, c = (x[k].to_numpy(float) for k in "OHLC"); D = x.index; n = len(c)
    val = (x.C * x.V).rolling(20).mean().to_numpy()
    m = pd.Series(c).rolling(20).mean().to_numpy(); sd = pd.Series(c).rolling(20).std(ddof=0).to_numpy(); up = m + 2 * sd
    red = CS.supertrend_red(h, l, c)
    r126 = pd.Series(c).pct_change(126).to_numpy(); hi52 = pd.Series(h).rolling(252, min_periods=120).max().to_numpy()
    out = []
    for i in range(22, n - 3):
        if D[i] < START or not val[i] >= 1e8:
            continue
        if not (c[i] > up[i] and c[i - 1] <= up[i - 1] and up[i] > up[i - 1] and h[i + 1] >= up[i + 1] and h[i + 2] >= up[i + 2]):
            continue
        j = i + 3; e = o[j]; st = l[i]
        if not e - st > e * 0.001:
            continue
        px = None; k = j
        for k in range(j, min(n, j + MAXH)):
            if l[k] <= st:
                px = min(o[k], st) if k > j else st; break
            if k + 1 >= n:
                break
            if red[k]:
                k += 1; px = o[k]; break
        openpos = px is None
        if px is None:
            px = c[k]
        out.append((sym, D[i + 2], D[j], D[k], px / e - 1 - COST, (e - st) / e, r126[i + 2], c[i + 2] / hi52[i + 2], val[i + 2], openpos))
    return out


def port(T, N, key, seed=None, a=START, b=None):
    T = T[(T.ed >= a) & ((T.ed < b) if b is not None else True)].copy()
    if seed is not None:
        T["k"] = np.random.default_rng(seed).random(len(T))
    else:
        T["k"] = {"RS": -T.rs, "NEAR": -T.near, "TIGHT": T.risk, "LIQ": -T.val}[key]
    T = T.sort_values(["ed", "k"])
    eq = 1.0; held = []; curve = [(a, 1.0)]; taken = []
    for ed, g in T.groupby("ed", sort=True):
        done = [p for p in held if p[0] <= ed]                 # exits up to (and on) this day free their slot first
        for p in sorted(done, key=lambda p: p[0]):
            eq += p[1] * p[2]; curve.append((p[0], eq))
        held = [p for p in held if p[0] > ed]
        syms = {p[3] for p in held}
        for r in g.itertuples():
            if len(held) >= N:
                break
            if r.sym in syms:
                continue
            amt = eq / N; held.append((r.xd, amt, r.ret, r.sym)); syms.add(r.sym); taken.append(r.ret)
    for p in sorted(held, key=lambda p: p[0]):
        eq += p[1] * p[2]; curve.append((p[0], eq))
    cv = pd.Series([v for _, v in curve], index=[d for d, _ in curve])
    end = T.xd.max() if b is None else b
    yrs = max(0.5, (end - a).days / 365.25)
    cg = (eq ** (1 / yrs) - 1) * 100 if eq > 0 else -100
    dd = ((cv / cv.cummax()) - 1).min() * 100
    tk = np.array(taken)
    return cg, dd, len(tk), (tk > 0).mean() * 100 if len(tk) else 0


def main():
    data = E.load(); rows = []
    for s, x in data.items():
        rows += trades(s, x)
    T = pd.DataFrame(rows, columns=["sym", "sig", "ed", "xd", "ret", "risk", "rs", "near", "val", "open"])
    nif = yf.download("^NSEI", start="2006-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    ok = (nif > nif.rolling(200).mean())
    T["mkt"] = T.sig.map(lambda d: bool(ok.asof(d)))
    print(f"R| {len(data)} stocks, {len(T)} buy trades 2008-26 (avg {T.ret.mean() * 100:+.2f}%, won {(T.ret > 0).mean() * 100:.0f}%, "
          f"hold median {(T.xd - T.ed).dt.days.median():.0f} days); open now {int(T.open.sum())}", flush=True)
    P = [(START, None, "2008-26"), (pd.Timestamp("2015-01-01"), pd.Timestamp("2023-01-01"), "2015-22"), (pd.Timestamp("2023-01-01"), None, "2023-26")]
    for flt, lab in ((False, "no market filter"), (True, "Nifty above 200-day")):
        Z = T[T.mkt] if flt else T
        print(f"R| ===== {lab}: {len(Z)} trades", flush=True)
        for N in (2, 3, 5, 10):
            for key in ("RS", "NEAR", "TIGHT", "LIQ", "RAND"):
                cells = []
                for a, b, pl in P:
                    if key == "RAND":
                        rs = [port(Z, N, key, seed=s, a=a, b=b) for s in range(20)]
                        cg, dd, nt, w = (np.mean([r[q] for r in rs]) for q in range(4))
                        lo = min(r[0] for r in rs); hi = max(r[0] for r in rs)
                        cells.append(f"{pl}: CAGR {cg:+5.1f}% ({lo:+.0f}..{hi:+.0f}) fall {dd:6.1f}% n {nt:4.0f} won {w:3.0f}%")
                    else:
                        cg, dd, nt, w = port(Z, N, key, a=a, b=b)
                        cells.append(f"{pl}: CAGR {cg:+5.1f}% fall {dd:6.1f}% n {nt:4d} won {w:3.0f}%")
                print(f"R|   {N:2d} slots {key:5} | " + " | ".join(cells), flush=True)
    lastd = T.sig.max()
    cur = T[T.open].sort_values("rs", ascending=False)
    print("R| open now (by 6-month return): " + ", ".join(f"{r.sym} {r.ed:%d %b} {r.ret * 100:+.0f}%" for r in cur.head(10).itertuples()), flush=True)
    print(f"R| last signal day {lastd:%Y-%m-%d}", flush=True)


if __name__ == "__main__":
    main()
