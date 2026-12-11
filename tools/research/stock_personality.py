"""Does each stock have a 'personality' that repeats? (11 Dec 2026, Amritpal: "I want our AI agent to get trained on individual chart
past behaviour and predict future probabilities ... how the chart breaks out, does it make patterns like flags, pennants, which EMA or
SMA it follows to take support or resistance, does it follow a particular pattern of Darvas or triangles" -> NSE liquid stocks first,
probabilities on each signal card.)

Before building per-stock probabilities into the app, test the idea itself: if a stock's OWN past success with a setup tells us
anything about its NEXT setup of the same kind, beyond what all stocks do.

Events per stock (NSE, Yahoo daily 2015-26, survivors, liquid >= Rs 2 cr/day, price >= 30), one per 10 sessions per type:
  breakouts : BO20 close above the prior 20-day high | BOX tight box (prior 15 days within 10%) broken | TRI triangle (prior 20 days:
              second half's high below the first half's, its low above -> contracting) broken above the last 10 days' high |
              PEN triangle after a pole (+15% in the 20 sessions before the triangle) | FLAG / TIGHT / BASE (our systems' signals)
  MA support: touch of EMA9, EMA21, SMA20, EMA50, SMA50, SMA100, SMA200 - MA rising over 10 sessions, the 5 closes before above it,
              the day's low within 1% above / 2% below it, close back above it
Outcome (same for every event, so types compare): buy next open, stop 1.5 ATR(14) below, target 3 ATR above (2R), 30 sessions,
stop first if both in one day, else R at the 30th close; 0.3% round-trip cost in R.
Personality = the stock's own record on that type from events whose 30 sessions had finished before this one (no look-ahead),
shrunk towards the all-stock rate: p = (wins + 10*p0) / (n + 10). Needs >= 5 earlier events.
Test: next-event R by tercile of p (low / mid / high personality), all years and last 3 / 1 years; ANY_BO pools all breakout types;
'favourite MA' = the MA with the best p among that stock's MAs (>= 5 touches each) - do touches of it beat its other MAs?
PILOT env = 150 stocks. Output data/research/stock_personality(_pilot).json"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..")); sys.path.insert(0, HERE)
import flag_volume as FV  # noqa: E402
from confluence_test import sys_signals  # noqa: E402

PILOT = bool(os.environ.get("PILOT"))
GAP, H, SL, TG, COST, K, MINN = 10, 30, 1.5, 3.0, 0.003, 10, 5
MAS = {"EMA9": ("e", 9), "EMA21": ("e", 21), "SMA20": ("s", 20), "EMA50": ("e", 50), "SMA50": ("s", 50), "SMA100": ("s", 100), "SMA200": ("s", 200)}
BOS = ("BO20", "BOX", "TRI", "PEN", "FLAG", "TIGHT", "BASE")


def signals(x):
    o, h, l, c = (x[k] for k in ("OPEN", "HIGH", "LOW", "CLOSE")); out = {}
    out["BO20"] = (c > h.shift(1).rolling(20).max()).values
    bh, bl = h.shift(1).rolling(15).max(), l.shift(1).rolling(15).min()
    out["BOX"] = ((bh / bl - 1 <= 0.10) & (c > bh)).values
    h1, h2 = h.shift(11).rolling(10).max(), h.shift(1).rolling(10).max()
    l1, l2 = l.shift(11).rolling(10).min(), l.shift(1).rolling(10).min()
    tri = (h2 < h1) & (l2 > l1) & (c > h2) & (c.shift(1) <= h2.shift(1))
    out["TRI"] = tri.values
    out["PEN"] = (tri & (c.shift(21) / c.shift(41) - 1 >= 0.15)).values
    S = sys_signals(x); out["FLAG"], out["TIGHT"], out["BASE"] = S["flag"], S["tight"], S["base"]
    for nm, (k_, w) in MAS.items():
        m = c.ewm(span=w, adjust=False).mean() if k_ == "e" else c.rolling(w).mean()
        above = (c.shift(1) > m.shift(1)).rolling(5).sum() == 5
        out[nm] = ((m > m.shift(10)) & above & (l <= m * 1.01) & (l >= m * 0.98) & (c > m)).values
    return out


def outcomes(sym, x, sig, typ):
    o, h, l, c = (x[k].to_numpy(float) for k in ("OPEN", "HIGH", "LOW", "CLOSE")); D = x.index; n = len(c)
    tr = np.maximum(h[1:] - l[1:], np.maximum(abs(h[1:] - c[:-1]), abs(l[1:] - c[:-1])))
    atr = np.r_[np.nan, pd.Series(tr).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()]
    rows = []; last = -999
    for t in np.where(sig)[0]:
        if t - last < GAP or t < 210 or t + H + 1 >= n or c[t] < 30 or not np.isfinite(atr[t]) or atr[t] < 0.005 * c[t] or D[t] < pd.Timestamp("2016-06-01"):
            continue
        last = t; e = o[t + 1]; a = atr[t]; st_, tg = e - SL * a, e + TG * a; r = None
        for q in range(t + 1, t + 1 + H):
            if l[q] <= st_:
                r = (min(o[q], st_) - e) / (SL * a); break
            if h[q] >= tg:
                r = TG / SL; break
        if r is None:
            r = (c[t + H] - e) / (SL * a)
        r = max(-3.0, r - COST * e / (SL * a))
        rows.append((sym, typ, t, D[t], r, r >= 1.9))
    return rows


def personality(E, p0):
    """for each event: shrunk win rate of the same stock+type from events finished (t + H + 1) before it"""
    E = E.sort_values(["sym", "typ", "t"]).reset_index(drop=True); P = np.full(len(E), np.nan); N = np.zeros(len(E), int)
    for (_, ty), g in E.groupby(["sym", "typ"], sort=False):
        t = g.t.to_numpy(); w = g.win.to_numpy(float); ix = g.index.to_numpy()
        for j in range(len(t)):
            m = t[:j] + H + 1 < t[j]; k = int(m.sum())
            N[ix[j]] = k
            if k >= MINN:
                P[ix[j]] = (w[:j][m].sum() + K * p0[ty]) / (k + K)
    E["p"] = P; E["k"] = N
    return E


def st(v):
    v = np.asarray(v, float)
    return dict(n=int(len(v)), avgR=round(float(v.mean()), 3), win=round(float((v >= 1.9).mean()) * 100, 1),
                t=round(float(v.mean() / (v.std() / np.sqrt(len(v)))), 2) if len(v) > 2 and v.std() > 0 else 0) if len(v) else None


def terciles(T):
    T = T.dropna(subset=["p"])
    if len(T) < 60:
        return None
    q1, q2 = T.p.quantile([1 / 3, 2 / 3])
    return dict(low=st(T[T.p <= q1].r), mid=st(T[(T.p > q1) & (T.p <= q2)].r), high=st(T[T.p > q2].r),
                p_low=round(float(T[T.p <= q1].p.mean()) * 100, 1), p_high=round(float(T[T.p > q2].p.mean()) * 100, 1))


def main():
    Pn = FV.load(); rows = []
    for k_, (sym, x) in enumerate(Pn.items()):
        try:
            for ty, s_ in signals(x).items():
                rows += outcomes(sym, x, s_, ty)
        except Exception as e:  # noqa: BLE001
            print("skip", sym, str(e)[:80])
        if k_ % 200 == 0:
            print("R| stocks", k_, "events", len(rows), flush=True)
    E = pd.DataFrame(rows, columns=["sym", "typ", "t", "d", "r", "win"])
    B = E[E.typ.isin(BOS)].copy(); B["typ"] = "ANY_BO"; E = pd.concat([E, B], ignore_index=True)
    p0 = E.groupby("typ").win.mean().to_dict()
    E = personality(E, p0); end = E.d.max(); res = dict(method=__doc__, types={})
    s_ = lambda d: f"{d['avgR']:+.2f}R win {d['win']}% n{d['n']} t{d['t']}" if d else "-"  # noqa: E731
    for ty in list(BOS) + ["ANY_BO"] + list(MAS):
        if ty not in p0:
            continue
        T = E[E.typ == ty]; o = dict(all=st(T.r), base_win=round(p0[ty] * 100, 1))
        for lab, T2 in (("all", T), ("last 3y", T[T.d > end - pd.DateOffset(years=3)]), ("last 1y", T[T.d > end - pd.DateOffset(years=1)])):
            tc = terciles(T2); o[lab + " terciles"] = tc
            if tc:
                print(f"R| {ty:7s} | {lab:7s} | all-stock win {p0[ty] * 100:.0f}% | stock's own past LOW ({tc['p_low']}%): {s_(tc['low'])} | MID: {s_(tc['mid'])} | "
                      f"HIGH ({tc['p_high']}%): {s_(tc['high'])}", flush=True)
        res["types"][ty] = o
    # favourite MA
    M = E[E.typ.isin(list(MAS))].sort_values(["sym", "t"]).reset_index(drop=True); fav = np.zeros(len(M), bool)
    for _, g in M.groupby("sym", sort=False):
        t = g.t.to_numpy(); ty = g.typ.to_numpy(); p = g.p.to_numpy(); pos = g.index.to_numpy(); best = {}; i = 0
        for j in range(len(t)):
            while i < j and t[i] + H + 1 < t[j]:
                if np.isfinite(p[i]):
                    best[ty[i]] = p[i]
                i += 1
            if np.isfinite(p[j]):
                fav[pos[j]] = len(best) >= 2 and max(best, key=best.get) == ty[j]
    M["fav"] = fav; M = M.dropna(subset=["p"])
    for lab, T in (("all", M), ("last 3y", M[M.d > end - pd.DateOffset(years=3)])):
        print(f"R| favourite MA | {lab} | touch of the stock's favourite MA: {s_(st(T[T.fav].r))} | its other MAs: {s_(st(T[~T.fav].r))}", flush=True)
    res["fav_ma"] = dict(fav=st(M[M.fav].r), other=st(M[~M.fav].r))
    os.makedirs("data/research", exist_ok=True)
    json.dump(res, open("data/research/stock_personality" + ("_pilot" if PILOT else "") + ".json", "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
