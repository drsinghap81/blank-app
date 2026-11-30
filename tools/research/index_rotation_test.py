"""Tradable version of the index shortlist (30 Nov 2026, Amritpal "yes" to: rotate into the top flagged sector/theme indices via ETFs).
Data: data/scan/sector_hist.csv.gz (NSE index closes, Nov 2015 ->). Index returns stand in for ETFs: 0.25% a switch (brokerage, STT on
ETF sell is nil but spread/impact) and 0.4% a year tracking cost; idle money earns 6% (liquid ETF).
Each Friday the app's Indices shortlist is replayed (index_flag_test: sector/theme only, app order).
Rules:
  TOPn-M  : at each month end hold the top n of the shortlist, equal weight; rebalance monthly
  TOPn-HOLD: buy an index when it enters the top n, hold until it leaves the whole shortlist (checked weekly), up to n slots
Compared with Nifty 50 and Nifty 500 (price indices: no dividends in either). Periods: 2017-26, 2021-26, 2023-26. Prints a summary."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import index_flag_test as IF  # noqa: E402
import sector_state as SS  # noqa: E402

COST, TRACK, CASH = 0.0025, 0.004, 0.06


def weekly_lists():
    H = pd.read_csv("data/scan/sector_hist.csv.gz", parse_dates=["Date"])
    P = H.pivot(index="Date", columns="INDEX", values="CLOSE").sort_index()
    D = P.index; fr = [d for d in pd.Series(D).groupby(pd.Series(D).dt.to_period("W-FRI")).max()][35:]
    lists = {}
    for d in fr:
        Q = P.loc[:d]; m = Q["NIFTY 500"].dropna(); mret = float(m.iloc[-1] / m.iloc[-64] - 1) if len(m) > 64 else np.nan
        L = []
        for name in Q.columns:
            if IF.kind(name) != "sector":
                continue
            c = Q[name].dropna()
            if len(c) < 160 or c.index[-1] != d:
                continue
            st = SS.state(c, mret, Q["NIFTY 50"])
            sl = SS.shortlist(st) if st else None
            if sl:
                L.append((name, sl, st))
        L.sort(key=lambda z: (IF.SL_ORD.get(z[1], 9), -(z[2]["tag"] == "leading"), -(1 if z[2].get("rs_6m_up") else 0), -(z[2].get("rs_6m") or -999)))
        lists[d] = [z[0] for z in L]
    return P, lists


def run(P, lists, n, mode, start):
    D = P.index; R = P.pct_change(fill_method=None)
    weeks = [d for d in sorted(lists) if d >= start]
    month_end = {d for d, nx in zip(weeks, weeks[1:] + [None]) if nx is None or nx.month != d.month}
    held = {}; eq = 1.0; curve = []; prev = None; switches = 0
    di = {d: i for i, d in enumerate(D)}
    for w in weeks:
        if prev is not None:                                         # returns from prev Friday to this Friday
            seg = D[(D > prev) & (D <= w)]
            for d in seg:
                if held:
                    r = np.nanmean([R.at[d, a] if np.isfinite(R.at[d, a]) else 0.0 for a in held]) - TRACK / 252
                    inv = min(1.0, len(held) / n)
                    eq *= 1 + inv * r + (1 - inv) * CASH / 252
                else:
                    eq *= 1 + CASH / 252
                curve.append((d, eq))
        L = lists[w]; top = L[:n]
        if mode == "M":
            if w in month_end or not held:
                new = set(top)
                ch = len(new ^ set(held)); switches += ch
                eq *= 1 - COST * ch / max(1, n)
                held = {a: 1 for a in new}
        else:
            for a in list(held):
                if a not in L:
                    held.pop(a); eq *= 1 - COST / n; switches += 1
            for a in top:
                if len(held) < n and a not in held:
                    held[a] = 1; eq *= 1 - COST / n; switches += 1
        prev = w
    cv = pd.Series(dict(curve)).sort_index()
    yrs = (cv.index[-1] - cv.index[0]).days / 365.25
    return (cv.iloc[-1] / cv.iloc[0]) ** (1 / yrs) - 1, (cv / cv.cummax() - 1).min(), switches / yrs, cv


def main():
    P, lists = weekly_lists()
    print(f"weeks {len(lists)}; last list: {lists[max(lists)][:8]}")
    for st in ("2017-01-01", "2021-01-01", "2023-01-01"):
        s = pd.Timestamp(st); cells = []
        for nm, b in (("Nifty 50", "NIFTY 50"), ("Nifty 500", "NIFTY 500")):
            x = P[b].loc[s:].dropna(); yrs = (x.index[-1] - x.index[0]).days / 365.25
            cells.append(f"{nm} {((x.iloc[-1] / x.iloc[0]) ** (1 / yrs) - 1) * 100:+5.1f}%/yr fall {((x / x.cummax()) - 1).min() * 100:5.1f}%")
        print(f"== from {st[:4]}: " + " | ".join(cells))
        for n in (1, 3, 5):
            for mode in ("M", "HOLD"):
                cg, dd, sw, _ = run(P, lists, n, mode, s)
                print(f"   top {n} {('monthly' if mode == 'M' else 'hold until it leaves'):22}: {cg * 100:+5.1f}%/yr fall {dd * 100:6.1f}%  switches {sw:4.1f}/yr")
    cg, dd, sw, cv = run(P, lists, 3, "M", pd.Timestamp("2017-01-01"))
    yr = cv.resample("YE").last().pct_change().dropna() * 100
    n50 = P["NIFTY 50"].dropna().resample("YE").last().pct_change().dropna() * 100
    print("top 3 monthly by year: " + " ".join(f"{d.year}:{v:+.0f}({n50.get(d, np.nan):+.0f})" for d, v in yr.items()))


if __name__ == "__main__":
    main()
