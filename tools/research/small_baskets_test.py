"""Small baskets of 4-5 stocks per industry / theme through Momentum + Cup 9/21 (2 Dec 2026, Amritpal: "If you club 4-5 of them into
a basket and if that basket comes in both system"). Follows claude/basket-chart-systems-test.md (20-stock baskets: rare signals).

Groups: NSE basic industries (group_pulse.json, today's members) and Nifty themes (data/universe/themes.csv). Each month-end, from each
group's liquid stocks (>= Rs 2 cr/day) pick N = 4 or 5 by
  'liq' : the most traded (60-day median value) - the industry leaders, a steady basket
  'str' : the best 6-month return - the strongest
Basket line = their equal-weight daily return next month (clipped +/-20%), minus 0.4% x turnover. The live systems run on the line
(tf921_long_base_test.trades_for 'live', high = close); a signal buys the whole basket. Pool of 10 slots (10% each) and 5 slots (20%).
Walk-forward: scored on 2010-18, shown on 2019-now; last 2 years too. Compared with the live stock systems on the same data.
Prints R| lines."""
import json
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402
from rule_baskets_test import port, score  # noqa: E402

TL.KEEP_OPEN = True
IS = (pd.Timestamp("2010-01-01"), pd.Timestamp("2018-12-31")); OOS = pd.Timestamp("2019-01-01")


def main():
    nif = yf.download("^NSEI", start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load()
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(C.index)
    C = C[C.index >= "2006-01-01"]; V = V.reindex(C.index)
    VAL = (C * V).rolling(60, min_periods=40).median(); LQ = (VAL >= 2e7).fillna(False)
    R1 = (C / C.shift(1) - 1).clip(-0.2, 0.2); LK = C / C.shift(126) - 1
    me = list(C.groupby(C.index.to_period("M")).tail(1).index)
    G = json.load(open("data/scan/group_pulse.json"))
    IND = {r["basic"]: [m["symbol"] for m in r["members"] if m["symbol"] in C.columns] for r in G["nse"]["rows"]}
    th = pd.read_csv("data/universe/themes.csv"); TH = {k: [s for s in g.Symbol if s in C.columns] for k, g in th.groupby("Theme")}
    groups = {**{("ind", k): v for k, v in IND.items() if len(v) >= 6}, **{("theme", k): v for k, v in TH.items() if len(v) >= 6}}
    print(f"R| groups: {sum(1 for k in groups if k[0] == 'ind')} industries, {sum(1 for k in groups if k[0] == 'theme')} themes (6+ stocks)", flush=True)

    def line(cols, N, how):
        ret = pd.Series(0.0, index=C.index); prev = set(); first = None
        for i, d in enumerate(me[:-1]):
            ok = LQ.loc[d, cols]
            key = (VAL if how == "liq" else LK).loc[d, cols][ok].dropna()
            pick = list(key.sort_values(ascending=False).head(N).index)
            if len(pick) < N:
                continue
            seg = (C.index > d) & (C.index <= me[i + 1]); fd = C.index[seg]
            ret[seg] = R1.loc[seg, pick].mean(axis=1).fillna(0)
            if len(fd):
                ret[fd[0]] -= 0.004 * (1.0 if not prev else len(set(pick) - prev) / len(pick)); first = first or fd[0]
            prev = set(pick)
        if first is None:
            return None
        lv = 100 * (1 + ret[ret.index >= first]).cumprod()
        return pd.DataFrame({"O": lv, "H": lv, "L": lv, "C": lv, "V": 1e12})
    TL.MINV, TL.COST = 0, 0.004
    res = []
    for kind in ("ind", "theme"):
        for N in (4, 5):
            for how in ("liq", "str"):
                T = []
                for (k_, g), cols in groups.items():
                    if k_ != kind:
                        continue
                    x = line(cols, N, how)
                    if x is None or len(x) < 400:
                        continue
                    try:
                        T += TL.trades_for(g, x, reg, "live")
                    except Exception:  # noqa: BLE001
                        pass
                T = pd.DataFrame(T)
                T = T[((T.sys == "tf") & (T.v == "B")) | ((T.sys == "mom") & (T.v == "C"))] if len(T) else T
                nm = f"{'industry' if kind == 'ind' else 'theme'} {N} {'most traded' if how == 'liq' else 'strongest'}"
                print(f"R| {nm}: {T.sym.nunique() if len(T) else 0} baskets signalled, {len(T)} signals ({(T.sys == 'mom').sum() if len(T) else 0} Momentum)", flush=True)
                for sl in (5, 10):
                    res.append((f"{nm}, {sl} slots", T, sl))
    TL.MINV, TL.COST = 2e7, 0.004
    S = []
    for s, x in P.items():
        try:
            S += TL.trades_for(s, x, reg, "live")
        except Exception:  # noqa: BLE001
            pass
    S = pd.DataFrame(S); S = S[((S.sys == "tf") & (S.v == "B")) | ((S.sys == "mom") & (S.v == "C"))]
    res.append(("LIVE stock systems, 10 slots", S, 10))
    f = lambda o: "n/a" if o is None else f"{o['cg']:+6.1f}%/yr {o['dd']:6.1f}% (n {o['n']}, avg {o['avg']:+.1f}%)"  # noqa: E731
    rows = [(nm, score(X, sl, *IS) if len(X) else None, score(X, sl, OOS) if len(X) else None,
             score(X, sl, nif.index[-1] - pd.DateOffset(years=2)) if len(X) else None) for nm, X, sl in res]
    cand = [r for r in rows if not r[0].startswith("LIVE") and r[1] is not None]
    if cand:
        best = max(cand, key=lambda r: r[1]["s"])
        print(f"R| ===== walk-forward best in 2010-18 = {best[0]} | in-sample {f(best[1])} | 2019-now {f(best[2])} | last 2y {f(best[3])}", flush=True)
    print("R| ===== every setting: 2010-18 | 2019-now | last 2 years", flush=True)
    for nm, a, b, c in sorted(rows, key=lambda r: -(r[1]["s"] if r[1] else -9)):
        print(f"R|   {nm:42} | {f(a)} | {f(b)} | {f(c)}", flush=True)


if __name__ == "__main__":
    main()
