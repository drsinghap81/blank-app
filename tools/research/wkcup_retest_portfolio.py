"""13 Dec 2026 (Amritpal: "Yes" - run the 10-position portfolio test of the weekly cup retest rule; claude/weekly-cup-wide-stop-retest-test.md).
Weekly cup live rules (tools/swing_systems.py) vs: when the stop (week low - 1/2 weekly ATR) is more than X% under the buy,
  skip   : ignore the trade
  rt     : wait up to 10 weeks for the price to come back to the rim (daily low <= rim x 1.02) -> limit buy rim x 1.02 (or the open
           if below); stop = rim - 1 weekly ATR; cancelled if a weekly close under the 30-week SMA comes first
  rto    : the same retest with the original stop
Portfolio: Rs 10 L start, 1% of equity at risk to the stop, max 20% of equity a stock, max 10 open, cash only, 0.4% costs a round
trip, first come first served (same-day ties in 3 random orders, the median shown). Exits: stop or next open after a weekly close
under the 30-week SMA (as live). NSE yfinance list (today's names)."""
import os, sys
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
from cupclose import cupclose  # noqa: E402
from swing_systems import _atr, BUF  # noqa: E402

COST = 0.004; WAIT_W = 10; NPOS = 10; RISK = 0.01; MAXW = 0.20; START = 1e6


def walk(o, l, c, j, stop, wend, complete, Wc, sma30, n):
    for q in range(j, n):
        if l[q] <= stop:
            return q, (min(o[q], stop) if q > j else stop)
        wq = int(np.searchsorted(wend, q))
        if wq < complete and wend[wq] == q and q > j and np.isfinite(sma30[wq]) and Wc[wq] < sma30[wq]:
            return (q + 1, o[q + 1]) if q + 1 < n else (n - 1, c[-1])
    return n - 1, c[-1]


def trades(sym, x):
    o, h, l, c, v = (x[k].to_numpy(float) for k in ("O", "H", "L", "C", "V")); n = len(c); ix = x.index
    val20 = pd.Series(c * v).rolling(20, min_periods=10).mean().to_numpy()
    wk = ix.to_period("W-FRI")
    W = pd.DataFrame({"h": x.H.groupby(wk).max(), "l": x.L.groupby(wk).min(), "c": x.C.groupby(wk).last()})
    wend = pd.Series(np.arange(n), index=ix).groupby(wk).max().to_numpy()
    complete = len(W) if ix[-1].weekday() == 4 else len(W) - 1
    Wh, Wl, Wc = W.h.to_numpy(float), W.l.to_numpy(float), W.c.to_numpy(float)
    watr = _atr(Wh, Wl, Wc); sma30 = pd.Series(Wc).rolling(30, min_periods=30).mean().to_numpy()
    out = []; busy = -1
    for w in range(110, complete):
        de = wend[w]
        if de <= busy or val20[de] < 2e7 or c[de] < 100 or ix[de] < pd.Timestamp("2016-06-01"):
            continue
        r_ = cupclose(Wh[:w + 1], Wc[:w + 1], 104, 26, -0.20)
        if not r_:
            continue
        rim = r_[1]; trig = Wh[w] * (1 + BUF); stop = Wl[w] - 0.5 * watr[w]
        j = next((q for q in range(de + 1, min(n, de + 6)) if h[q] >= trig), None)
        if j is None:
            continue
        ent = max(o[j], trig); dist = 1 - stop / ent
        k, px = walk(o, l, c, j, stop, wend, complete, Wc, sma30, n)
        rec = dict(sym=sym, dist=dist, base=(ix[j], ent, ix[k], px, stop, k == n - 1))
        for nm, keep_os in (("rt", False), ("rto", True)):
            res = None
            for q in range(de + 1, min(n, de + 1 + WAIT_W * 5)):
                if l[q] <= rim * 1.02:
                    e2 = min(o[q], rim * 1.02); s2 = stop if keep_os else rim - watr[w]
                    if s2 < e2:
                        k2, p2 = walk(o, l, c, q, s2, wend, complete, Wc, sma30, n)
                        res = (ix[q], e2, ix[k2], p2, s2, k2 == n - 1)
                    break
                wq = int(np.searchsorted(wend, q))
                if wq < complete and wend[wq] == q and np.isfinite(sma30[wq]) and Wc[wq] < sma30[wq]:
                    break
            rec[nm] = res
        out.append(rec); busy = k
    return out


def simulate(T, closes, seed):
    rng = np.random.default_rng(seed)
    T = sorted(T, key=lambda t: (t[1], rng.random()))
    days = closes.index[(closes.index >= pd.Timestamp("2016-06-01"))]
    by_in = {}
    for t in T:
        by_in.setdefault(t[1], []).append(t)
    cash = START; pos = []; eq = []; ntr = 0
    for d in days:
        keep = []
        for p in pos:                                  # exits first (at their exit price on their exit day)
            if p["out"] <= d:
                cash += p["q"] * p["px_out"] * (1 - COST / 2)
            else:
                keep.append(p)
        pos = keep
        mv = sum(p["q"] * (closes.at[d, p["sym"]] if np.isfinite(closes.at[d, p["sym"]]) else p["last"]) for p in pos)
        E = cash + mv
        for t in by_in.get(d, []):
            sym, din, e, dout, px, stop = t
            if len(pos) >= NPOS or any(p["sym"] == sym for p in pos):
                continue
            q = min(RISK * E / (e - stop), MAXW * E / e, cash / (e * (1 + COST / 2)))
            if q * e < 0.02 * E:
                continue
            cash -= q * e * (1 + COST / 2); ntr += 1
            pos.append(dict(sym=sym, q=q, out=dout, px_out=px, last=e))
        for p in pos:
            v_ = closes.at[d, p["sym"]]
            if np.isfinite(v_):
                p["last"] = v_
        eq.append(cash + sum(p["q"] * p["last"] for p in pos))
    return pd.Series(eq, index=days), ntr


def stats(S):
    def cagr(a, b):
        s = S[(S.index >= a) & (S.index < b)]
        if len(s) < 50:
            return float("nan")
        return ((s.iloc[-1] / s.iloc[0]) ** (365.25 / (s.index[-1] - s.index[0]).days) - 1) * 100
    dd = (S / S.cummax() - 1).min() * 100
    l12 = S[S.index >= S.index[-1] - pd.DateOffset(months=12)]
    return dict(all=cagr("2016-06-01", "2030"), a=cagr("2017-01-01", "2023-01-01"), b=cagr("2023-01-01", "2030"), l12=(l12.iloc[-1] / l12.iloc[0] - 1) * 100, dd=dd)


X = AC.load(); R = []
for s, x in X.items():
    try:
        R += trades(s, x)
    except Exception:  # noqa: BLE001
        pass
print("R| weekly cup fills", len(R))
syms = sorted({r["sym"] for r in R})
closes = pd.DataFrame({s: X[s].C for s in syms}).sort_index().ffill()
def with_sym(key):
    out = []
    for r in R:
        t = r[key]
        if t:
            out.append((r["sym"],) + t[:5] + (r["dist"],))
    return out
B, RT, RTO = with_sym("base"), with_sym("rt"), with_sym("rto")
V = {"live (take all)": B}
for X_ in (0.12, 0.15, 0.20):
    p = int(X_ * 100); nar = [t for t in B if t[6] <= X_]
    V[f"skip > {p}%"] = nar
    V[f"> {p}%: retest, stop rim-1ATR"] = nar + [t for t in RT if t[6] > X_ and 1 - t[5] / t[2] <= X_]
    V[f"> {p}%: retest, original stop"] = nar + [t for t in RTO if t[6] > X_ and 1 - t[5] / t[2] <= 0.25]
for k, T in V.items():
    res = []
    for seed in (1, 2, 3):
        S, ntr = simulate([t[:6] for t in T], closes, seed); res.append((stats(S), ntr))
    res.sort(key=lambda z: z[0]["all"]); st, ntr = res[1]
    print(f"R| {k:32s}: CAGR {st['all']:5.1f}%  worst fall {st['dd']:6.1f}%  2017-22 {st['a']:5.1f}%  2023-26 {st['b']:5.1f}%  last 12m {st['l12']:+6.1f}%  "
          f"trades taken {ntr} of {len(T)}  (CAGR range {res[0][0]['all']:.1f}-{res[2][0]['all']:.1f})", flush=True)
