"""Rule-built baskets run through Momentum + Cup 9/21, with a walk-forward check (2 Dec 2026, Amritpal: "you can tune or use different
combinations of stocks to bring a basket to both systems" -> "yes check"; follows claude/basket-chart-systems-test.md).

No hindsight: every basket is rebuilt from data known on the day.
1. STRENGTH baskets - at each month-end, per NSE sector (sector_weights.nse_members, today's sets) or the whole market, the top N liquid
   stocks (>= Rs 2 cr/day) by L-day return; the basket line = their equal-weight daily return next month (clipped +/-20%), minus 0.4% x
   the monthly turnover. The live systems run on that line (tf921_long_base_test.trades_for 'live'; high = close); a signal buys the
   whole basket (its line return from entry to exit, 0.4% round trip).
   Grid: L 126 / 252 days, N 10 / 20, slots 3 (33% each) / 5 (20%) / 10 (10%).
2. CLUSTER baskets - the live stock signals (same engine), grouped by NSE industry (group_pulse.json): a signal counts as clustered
   when at least K-1 other signals in the same industry entered in the previous 30 days. Basket = the clustered signals, each its own
   trade. Grid: K 2 / 3, slots 5 / 10.
Walk-forward: every setting is scored on entries 2010-2018 (return a year / worst fall); the best in-sample setting is then shown on
2019-now, which it never saw, next to every other setting and the live stock systems. Prints R| lines."""
import json
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402
from sector_weights import nse_members  # noqa: E402

TL.KEEP_OPEN = True
IS = (pd.Timestamp("2010-01-01"), pd.Timestamp("2018-12-31")); OOS = pd.Timestamp("2019-01-01")


def port(X, slots):
    X = X.sort_values(["d", "sym"]); eq = 1.0; op = []; peak = 1.0; mdd = 0.0; w = 1 / slots
    for r in X.itertuples():
        for p in sorted([p for p in op if p[0] <= r.d]):
            eq += p[1]; peak = max(peak, eq); mdd = min(mdd, eq / peak - 1)
        op = [p for p in op if p[0] > r.d]
        if len(op) < slots:
            op.append((r.dx, w * eq * r.ret))
    for p in sorted(op):
        eq += p[1]; peak = max(peak, eq); mdd = min(mdd, eq / peak - 1)
    yrs = max((X.dx.max() - X.d.min()).days / 365.25, 1)
    return (max(eq, 1e-9) ** (1 / yrs) - 1) * 100, mdd * 100


def score(X, slots, a, b=None):
    Z = X[(X.d >= a) & ((X.d <= b) if b is not None else True)]
    if len(Z) < 5:
        return None
    cg, dd = port(Z, slots)
    return dict(cg=cg, dd=dd, n=len(Z), avg=Z.ret.mean() * 100, s=cg / max(abs(dd), 3))


def main():
    nif = yf.download("^NSEI", start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load()
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(C.index)
    C = C[C.index >= "2006-01-01"]; V = V.reindex(C.index)
    liq = (C * V).rolling(60, min_periods=40).median() >= 2e7
    R1 = (C / C.shift(1) - 1).clip(-0.2, 0.2)
    LK = {L: C / C.shift(L) - 1 for L in (126, 252)}
    LQ = liq.fillna(False)
    me = C.groupby(C.index.to_period("M")).tail(1).index           # last session of each month
    M, _mc, _u = nse_members(); groups = {k: [s for s in v if s in C.columns] for k, v in M.items()}
    groups = {k: v for k, v in groups.items() if len(v) >= 15}; groups["WHOLE MARKET"] = list(C.columns)

    def line(cols, L, N):
        cols = [c for c in cols if c in C.columns]
        ret = pd.Series(0.0, index=C.index); prev = set(); started = False
        for i, d in enumerate(me[:-1]):
            lk = LK[L].loc[d, cols]
            ok = LQ.loc[d, cols] & lk.notna()
            pick = list(lk[ok].sort_values(ascending=False).head(N).index)
            if len(pick) < max(5, N // 2):
                continue
            started = True
            nxt = me[i + 1]; seg = (C.index > d) & (C.index <= nxt)
            ret[seg] = R1.loc[seg, pick].mean(axis=1).fillna(0)
            turn = 1.0 if not prev else len(set(pick) - prev) / len(pick)
            fd = C.index[seg]
            if len(fd):
                ret[fd[0]] -= 0.004 * turn
            prev = set(pick)
        if not started:
            return None
        lv = (1 + ret).cumprod(); first = ret.ne(0).idxmax(); lv = lv[lv.index >= first]
        return pd.DataFrame({"O": lv, "H": lv, "L": lv, "C": lv, "V": 1e12})

    TL.MINV, TL.COST = 0, 0.004
    res = []
    for L in (126, 252):
        for N in (10, 20):
            T = []
            for g, cols in groups.items():
                x = line(cols, L, N)
                if x is None or len(x) < 400:
                    continue
                try:
                    T += TL.trades_for(f"{g}", x, reg, "live")
                except Exception as ex:  # noqa: BLE001
                    print("err", g, ex)
            T = pd.DataFrame(T)
            T = T[((T.sys == "tf") & (T.v == "B")) | ((T.sys == "mom") & (T.v == "C"))]
            print(f"R| strength L{L} N{N}: {T.sym.nunique()} baskets signalled, {len(T)} signals (2010+ {int((T.d >= '2010-01-01').sum())})", flush=True)
            for slots in (3, 5, 10):
                res.append((f"STRENGTH L{L} top{N} {slots} slots", T, slots))
    # cluster baskets from the live stock signals
    TL.MINV, TL.COST = 2e7, 0.004
    S = []
    for s, x in P.items():
        try:
            S += TL.trades_for(s, x, reg, "live")
        except Exception:  # noqa: BLE001
            pass
    S = pd.DataFrame(S); S = S[((S.sys == "tf") & (S.v == "B")) | ((S.sys == "mom") & (S.v == "C"))].copy()
    G = json.load(open("data/scan/group_pulse.json")); ind = {m["symbol"]: r["basic"] for r in G["nse"]["rows"] for m in r["members"]}
    S["ind"] = S.sym.map(ind)
    S = S.sort_values("d").reset_index(drop=True)
    cnt = []
    for r in S.itertuples():
        if not isinstance(r.ind, str):
            cnt.append(0); continue
        w = S[(S.ind == r.ind) & (S.d < r.d) & (S.d >= r.d - pd.Timedelta(days=30))]
        cnt.append(w.sym.nunique())
    S["cl"] = cnt
    for K in (2, 3):
        for slots in (5, 10):
            res.append((f"CLUSTER K{K} {slots} slots", S[S.cl >= K - 1], slots))
    res.append(("LIVE stock systems 10 slots", S, 10))
    print(f"R| live stock signals {len(S)}; with an industry {int(S.ind.notna().sum())}; clustered K2 {int((S.cl >= 1).sum())}, K3 {int((S.cl >= 2).sum())}", flush=True)
    rows = []
    for nm, X, sl in res:
        a = score(X, sl, *IS); b = score(X, sl, OOS); c = score(X, sl, nif.index[-1] - pd.DateOffset(years=2))
        rows.append((nm, a, b, c))
    f = lambda o: "n/a" if o is None else f"{o['cg']:+6.1f}%/yr {o['dd']:6.1f}% (n {o['n']}, avg {o['avg']:+.1f}%)"  # noqa: E731
    cand = [r for r in rows if not r[0].startswith("LIVE") and r[1] is not None]
    best = max(cand, key=lambda r: r[1]["s"])
    print(f"R| ===== walk-forward: best in 2010-18 (return / worst fall) = {best[0]}", flush=True)
    print(f"R|   in-sample 2010-18: {f(best[1])} | OUT-OF-SAMPLE 2019-now: {f(best[2])} | last 2y: {f(best[3])}", flush=True)
    print("R| ===== every setting: 2010-18 | 2019-now | last 2 years", flush=True)
    for nm, a, b, c in sorted(rows, key=lambda r: -(r[1]["s"] if r[1] else -9)):
        print(f"R|   {nm:34} | {f(a)} | {f(b)} | {f(c)}", flush=True)


if __name__ == "__main__":
    main()
