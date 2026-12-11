"""Recent-behaviour version of stock_personality.py (11 Dec 2026, Amritpal: "Ok maybe in recent period the behaviour can repeat").
Same events and outcomes; the stock's personality is built only from its RECENT finished events of the same type:
  1y  = events in the last 250 sessions (>= 3), shrink 5 | 6m = last 125 sessions (>= 2), shrink 3 | last5 = its last 5 events (>= 3), shrink 5
  3m  = last 63 sessions (>= 2), shrink 3 | all = full history (>= 5), shrink 10 (the earlier test, for comparison)
Plus a cross-type check: a stock's recent breakout record (ANY_BO, last 250 sessions) vs its next MA-touch, and the reverse.
Next-event win % and R by tercile of personality, all years and last 3 years. PILOT env = 150 stocks."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import stock_personality as SP  # noqa: E402

H = SP.H
MODES = [("all", None, None, 5, 10), ("1y", 250, None, 3, 5), ("6m", 125, None, 2, 3), ("3m", 63, None, 2, 3), ("last5", None, 5, 3, 5)]


def pers(E, p0, win, lastn, minn, k):
    E = E.sort_values(["sym", "typ", "t"]).reset_index(drop=True); P = np.full(len(E), np.nan)
    for (_, ty), g in E.groupby(["sym", "typ"], sort=False):
        t = g.t.to_numpy(); w = g.win.to_numpy(float); ix = g.index.to_numpy()
        for j in range(len(t)):
            m = t[:j] + H + 1 < t[j]
            if win:
                m &= t[:j] >= t[j] - win
            idx = np.flatnonzero(m)
            if lastn:
                idx = idx[-lastn:]
            if len(idx) >= minn:
                P[ix[j]] = (w[:j][idx].sum() + k * p0[ty]) / (len(idx) + k)
    E["p"] = P
    return E


def terc(T):
    T = T.dropna(subset=["p"])
    if len(T) < 90:
        return "-"
    q1, q2 = T.p.quantile([1 / 3, 2 / 3]); G = [T[T.p <= q1], T[(T.p > q1) & (T.p <= q2)], T[T.p > q2]]
    if len(G[0]) < 20 or len(G[2]) < 20:
        return "-"
    f = lambda d: f"{(d.r >= 1.9).mean() * 100:.1f}% {d.r.mean():+.2f}R"  # noqa: E731
    return (f"past {G[0].p.mean() * 100:.0f}%->{f(G[0])} | mid {f(G[1])} | past {G[2].p.mean() * 100:.0f}%->{f(G[2])} | n{len(T)} "
            f"| high-low {((G[2].r >= 1.9).mean() - (G[0].r >= 1.9).mean()) * 100:+.1f} pts")


def main():
    Pn = SP.FV.load(); rows = []
    for k_, (sym, x) in enumerate(Pn.items()):
        try:
            for ty, s_ in SP.signals(x).items():
                rows += SP.outcomes(sym, x, s_, ty)
        except Exception as e:  # noqa: BLE001
            print("skip", sym, str(e)[:80])
    E = pd.DataFrame(rows, columns=["sym", "typ", "t", "d", "r", "win"])
    B = E[E.typ.isin(SP.BOS)].copy(); B["typ"] = "ANY_BO"
    M = E[E.typ.isin(list(SP.MAS))].copy(); M["typ"] = "ANY_MA"
    E = pd.concat([E, B, M], ignore_index=True); p0 = E.groupby("typ").win.mean().to_dict(); end = E.d.max()
    types = [t for t in ["ANY_BO", "BO20", "BOX", "TRI", "TIGHT", "ANY_MA", "EMA9", "EMA21", "SMA20", "EMA50", "SMA50", "SMA100", "SMA200"] if t in p0]
    for nm, win, lastn, minn, k in MODES:
        X = pers(E, p0, win, lastn, minn, k)
        for ty in types:
            T = X[X.typ == ty]
            print(f"R| {nm:5s} | {ty:6s} | all years: {terc(T)}", flush=True)
            print(f"R| {nm:5s} | {ty:6s} | last 3y  : {terc(T[T.d > end - pd.DateOffset(years=3)])}", flush=True)
    # cross-type: recent (1y) breakout record -> next MA touch, and recent MA-touch record -> next breakout
    X = pers(E[E.typ.isin(["ANY_BO", "ANY_MA"])], p0, 250, None, 3, 5)
    for a, b in (("ANY_BO", "ANY_MA"), ("ANY_MA", "ANY_BO")):
        S = X[X.typ == a].sort_values("t"); Tb = X[X.typ == b].copy(); Tb["p"] = np.nan; out = []
        for sym, g in Tb.groupby("sym"):
            s = S[S.sym == sym]
            if not len(s):
                continue
            j = np.searchsorted(s.t.to_numpy(), g.t.to_numpy(), side="right") - 1
            ok = j >= 0; pp = np.full(len(g), np.nan); pp[ok] = s.p.to_numpy()[j[ok]]
            out.append(pd.Series(pp, index=g.index))
        if out:
            Tb["p"] = pd.concat(out)
        print(f"R| cross | recent {a} record -> next {b}: {terc(Tb)}", flush=True)


if __name__ == "__main__":
    main()
