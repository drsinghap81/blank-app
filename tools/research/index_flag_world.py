"""Index shortlist first flags + rotation for the US and ASX (30 Nov 2026, Amritpal: "check for all other markets as well").
Same replay as index_flag_test.py / index_rotation_test.py, on the files the app's US / ASX Indices tab uses:
  US : data/scan/us/sector_hist.csv.gz - sector and theme ETFs (XLK, SMH, XBI, ITA, KRE...), benchmark S&P 500 (^GSPC)
  ASX: data/scan/asx/sector_hist.csv.gz - S&P/ASX sector indices (^AXFJ, ^AXMJ, ^AXGD...), benchmark S&P/ASX 200 (^AXJO)
  (UK has broad indices only - no sector list to test.)
Broad indices (S&P 500, Nasdaq, Dow, Russell, MDY, RSP / ASX 200, All Ords, small ords...) are excluded from the list.
NOTE US: the ETFs are dividend-adjusted, ^GSPC is a price index -> sector returns carry ~1.5-2%/yr of dividends the benchmark lacks
(~0.4-0.5 pts per 3 months); the dividend-neutral comparison is shown as "vs bench - div".
Flags: an index enters the shortlist top 5 after >= 4 weeks off it; returns 21 / 63 sessions later. Rotation: top n, monthly or
hold-until-out, 0.1% a switch, 6% (US 4%, ASX 4%) idle cash. Periods 2010-26, 2017-26, 2021-26, 2023-26. Prints a summary."""
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import sector_state as SS  # noqa: E402

SL_ORD = {"cup_breakout": 0, "new_high": 1, "cup_forming": 2, "near": 3, "trend": 4}
CFG = {"US": dict(bench="^GSPC", div=0.018, cash=0.035), "ASX": dict(bench="^AXJO", div=0.0, cash=0.035)}


def lists_for(mkt):
    H = pd.read_csv(f"data/scan/{mkt.lower()}/sector_hist.csv.gz", parse_dates=["Date"])
    P = H.pivot(index="Date", columns="INDEX", values="CLOSE").sort_index()
    P = P[P.index >= "2007-01-01"]
    S = json.load(open(f"data/scan/{mkt.lower()}/sectors.json"))
    broad = set(S.get("broad") or []) | {CFG[mkt]["bench"]}
    names = S.get("names") or {}
    cand = [c for c in P.columns if c not in broad]
    b = CFG[mkt]["bench"]
    D = P.index; fr = [d for d in pd.Series(D).groupby(pd.Series(D).dt.to_period("W-FRI")).max()][35:]
    lists = {}
    for d in fr:
        if d < pd.Timestamp("2009-06-01"):
            continue
        Q = P.loc[:d]; m = Q[b].dropna(); mret = float(m.iloc[-1] / m.iloc[-64] - 1) if len(m) > 64 else np.nan
        L = []
        for name in cand:
            c = Q[name].dropna()
            if len(c) < 160 or c.index[-1] != d:
                continue
            st = SS.state(c, mret, Q[b])
            sl = SS.shortlist(st) if st else None
            if sl:
                L.append((name, sl, st))
        L.sort(key=lambda z: (SL_ORD.get(z[1], 9), -(z[2]["tag"] == "leading"), -(1 if z[2].get("rs_6m_up") else 0), -(z[2].get("rs_6m") or -999)))
        lists[d] = [z[0] for z in L]
    return P, lists, names, b, cand


def flags_test(mkt, P, lists, names, b):
    D = P.index; di = {d: i for i, d in enumerate(D)}; weeks = sorted(lists); wi = {d: k for k, d in enumerate(weeks)}
    out = []; last = {}
    for w in weeks:
        for a in lists[w][:5]:
            if a not in last or wi[w] - last[a] > 4:
                out.append((w, a))
            last[a] = wi[w]
    div = CFG[mkt]["div"]
    for h, lab in ((21, "1 month"), (63, "3 months")):
        R = []
        for w, a in out:
            i = di[w]
            if i + h >= len(D):
                continue
            x0, x1, b0, b1 = P[a].iloc[i], P[a].iloc[i + h], P[b].iloc[i], P[b].iloc[i + h]
            if all(np.isfinite(v) for v in (x0, x1, b0, b1)):
                R.append((w, a, (x1 / x0 - 1) * 100, (b1 / b0 - 1) * 100))
        if not R:
            continue
        X = pd.DataFrame(R, columns=["w", "a", "r", "b"]); X["ex"] = X.r - X.b - div * 100 * h / 252
        for per, a0 in (("2010-26", "2009-01-01"), ("2017-26", "2017-01-01"), ("2023-26", "2023-01-01")):
            Z = X[X.w >= a0]
            print(f"   {mkt} first top-5 flag, {lab:8} {per}: n {len(Z):4} avg {Z.r.mean():+5.2f}% vs {b} {Z.ex.mean():+5.2f} pts"
                  f"{' (after the dividend gap)' if div else ''} beat {(Z.ex > 0).mean() * 100:3.0f}%", flush=True)
        if h == 63:
            by = X.groupby("a").ex.agg(["mean", "count", lambda s: (s > 0).mean() * 100])
            by = by[by["count"] >= 4].sort_values("mean", ascending=False)
            print(f"   by index (3 months, n>=4): " + " | ".join(f"{names.get(k, k)} {r['mean']:+.1f} ({int(r['count'])}, {r.iloc[2]:.0f}%)" for k, r in by.iterrows()), flush=True)


def rotation(mkt, P, lists, b):
    R = P.pct_change(fill_method=None); D = P.index; cash = CFG[mkt]["cash"]; div = CFG[mkt]["div"]
    for st in ("2010-01-01", "2017-01-01", "2021-01-01", "2023-01-01"):
        s = pd.Timestamp(st)
        x = P[b].loc[s:].dropna(); yrs = (x.index[-1] - x.index[0]).days / 365.25
        bcg = ((x.iloc[-1] / x.iloc[0]) ** (1 / yrs) - 1) * 100 + div * 100; bdd = ((x / x.cummax()) - 1).min() * 100
        cells = [f"{b} (+div) {bcg:+5.1f}%/yr fall {bdd:5.1f}%"]
        for n, mode in ((1, "M"), (3, "M"), (3, "H"), (5, "H")):
            weeks = [d for d in sorted(lists) if d >= s]
            mend = {d for d, nx in zip(weeks, weeks[1:] + [None]) if nx is None or nx.month != d.month}
            held = set(); eq = 1.0; curve = []; prev = None
            for w in weeks:
                if prev is not None:
                    for d in D[(D > prev) & (D <= w)]:
                        if held:
                            r = np.nanmean([R.at[d, a] if np.isfinite(R.at[d, a]) else 0.0 for a in held]); inv = min(1.0, len(held) / n)
                            eq *= 1 + inv * r + (1 - inv) * cash / 252
                        else:
                            eq *= 1 + cash / 252
                        curve.append((d, eq))
                L = lists[w]
                if mode == "M":
                    if w in mend or not held:
                        new = set(L[:n]); eq *= 1 - 0.001 * len(new ^ held) / n; held = new
                else:
                    for a in list(held):
                        if a not in L:
                            held.discard(a); eq *= 1 - 0.001 / n
                    for a in L[:n]:
                        if len(held) < n and a not in held:
                            held.add(a); eq *= 1 - 0.001 / n
                prev = w
            cv = pd.Series(dict(curve)).sort_index(); yrs = (cv.index[-1] - cv.index[0]).days / 365.25
            cells.append(f"top{n} {'monthly' if mode == 'M' else 'hold'} {((cv.iloc[-1] / cv.iloc[0]) ** (1 / yrs) - 1) * 100:+5.1f}% fall {(cv / cv.cummax() - 1).min() * 100:5.1f}%")
        print(f"   {mkt} rotation from {st[:4]}: " + " | ".join(cells), flush=True)


def main():
    for mkt in ("US", "ASX"):
        P, lists, names, b, cand = lists_for(mkt)
        print(f"== {mkt}: {len(cand)} sector/theme indices, {len(lists)} weeks; list now: {[names.get(a, a) for a in lists[max(lists)][:6]]}", flush=True)
        flags_test(mkt, P, lists, names, b)
        rotation(mkt, P, lists, b)


if __name__ == "__main__":
    main()
