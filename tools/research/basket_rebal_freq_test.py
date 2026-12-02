"""(2 Dec 2026, Amritpal: "Ok let's keep 5 but check fortnight rebalance as well") - rebalance frequency for the 5-strongest baskets:
monthly vs fortnightly vs weekly re-pick (same engine; REBAL env). Derived from tools/research/basket_size_test.py.
Basket size: the N strongest stocks per theme / industry, N = 5 / 10 / 15 / 20 / 25 (2 Dec 2026, Amritpal: "If you increase the
stocks in it to 10 15 20 25 how does it perform"). Same engine as claude/small-industry-theme-baskets-test.md: monthly re-pick by
6-month return among liquid stocks (>= Rs 2 cr/day), equal-weight line minus 0.4% x turnover, live systems on the line (Momentum 24+,
Cup 9/21 12-23), pools of 5 slots. A group joins only if it has at least N + 2 stocks (so the pick is still a choice).
Each size is also shown on the same groups only (the groups big enough for 25), so sizes compare like for like. Prints R| lines."""
import json
import os
import sys

import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402
from rule_baskets_test import port  # noqa: E402

TL.KEEP_OPEN = True; TL.MINV, TL.COST = 0, 0.004
SIZES = (5,)
FREQS = ("monthly", "fortnightly", "weekly")


def main():
    nif = yf.download("^NSEI", start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load()
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(C.index)
    C = C[C.index >= "2006-01-01"]; V = V.reindex(C.index)
    LQ = ((C * V).rolling(60, min_periods=40).median() >= 2e7).fillna(False)
    R1 = (C / C.shift(1) - 1).clip(-0.2, 0.2); LK = C / C.shift(126) - 1
    ME = list(C.groupby(C.index.to_period("M")).tail(1).index)
    WE = list(C.groupby(C.index.to_period("W-FRI")).tail(1).index)
    REB = {"monthly": ME, "fortnightly": WE[1::2], "weekly": WE}
    G = json.load(open("data/scan/group_pulse.json"))
    GR = {("industry", r["basic"]): [m["symbol"] for m in r["members"] if m["symbol"] in C.columns] for r in G["nse"]["rows"]}
    th = pd.read_csv("data/universe/themes.csv")
    GR.update({("theme", k): [s for s in g.Symbol if s in C.columns] for k, g in th.groupby("Theme")})
    T = {}
    for (kind, g), cols in GR.items():
        for N in FREQS:
            me = REB[N]
            if len(cols) < 7:
                continue
            ret = pd.Series(0.0, index=C.index); prev = set(); first = None
            for i, d in enumerate(me[:-1]):
                k = LK.loc[d, cols][LQ.loc[d, cols]].dropna()
                pick = list(k.sort_values(ascending=False).head(5).index)
                if len(pick) < 5:
                    continue
                seg = (C.index > d) & (C.index <= me[i + 1]); fd = C.index[seg]
                ret[seg] = R1.loc[seg, pick].mean(axis=1).fillna(0)
                if len(fd):
                    ret[fd[0]] -= 0.004 * (1.0 if not prev else len(set(pick) - prev) / len(pick)); first = first or fd[0]
                prev = set(pick)
            if first is None:
                continue
            lv = 100 * (1 + ret[ret.index >= first]).cumprod()
            x = pd.DataFrame({"O": lv, "H": lv, "L": lv, "C": lv, "V": 1e12})
            if len(x) < 400:
                continue
            tr = [dict(t, grp=g) for t in TL.trades_for(g, x, reg, "live") if (t["sys"] == "tf" and t["v"] == "B") or (t["sys"] == "mom" and t["v"] == "C")]
            T.setdefault((kind, N), []).extend(tr)
    big = {g for (k_, g), cols in GR.items() if len(cols) >= 27}
    last = C.index[-1]
    for kind in ("theme", "industry"):
        ng = {N: len({t["grp"] for t in T.get((kind, N), [])}) for N in FREQS}
        print(f"R| ===== {kind}: groups with a signal by size {ng}; like-for-like set = {len([g for (k_, g) in GR if k_ == kind and g in big])} groups with 27+ stocks", flush=True)
        for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2019-01-01"), "2019+"), (pd.Timestamp("2010-01-01"), "2010+")):
            for sub in ("all groups",):
                cells = []
                for N in FREQS:
                    X = pd.DataFrame(T.get((kind, N), []))
                    if len(X):
                        X = X[X.d >= a]
                        if sub != "all groups":
                            X = X[X.grp.isin(big)]
                    if len(X) < 3:
                        cells.append(f"{N}: n {len(X)}"); continue
                    cg, dd = port(X, 5)
                    cells.append(f"{N}: {cg:+5.1f}%/yr {dd:4.0f}% (n {len(X)}, avg {X.ret.mean() * 100:+.0f}%, win {(X.ret > 0).mean() * 100:.0f}%)")
                print(f"R|   {lab:7} {sub:15} | " + " | ".join(cells), flush=True)


if __name__ == "__main__":
    main()
