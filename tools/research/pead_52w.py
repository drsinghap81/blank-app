"""Edge Scout 14 Dec 2026, P4: results drift (12 Dec P2, pead_nse.py) split by distance from the 52-week high on the
reaction day (George & Hwang 2004: investors anchor on the 52-week high, so good news near it is under-reacted to).
Same events, rules and costs as pead_nse.py: reaction (d0-1..d0+1 vs Nifty) >= 4% / 6%, volume >= 2x, profit >= +20%
y/y; buy at the d0+2 open; exit on a close 5% under the pre-results close (next open) or after HOLD sessions.
Buckets by close(d0+1) / 252-day high: NEAR (>= 0.95), MID (0.85-0.95), FAR (< 0.85)."""
import numpy as np
import pandas as pd
import yfinance as yf

from es_common import PILOT, load_panel, portfolio, report
from pead_nse import results

COST = 0.004


def main():
    P = load_panel("NSE", start="2014-01-01", limit=300 if PILOT else None)
    idx = P["C"].index
    nif = yf.download("^NSEI", start="2014-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    nif.index = pd.to_datetime(nif.index).tz_localize(None); nif = nif.reindex(idx).ffill().values
    O, C, V = P["O"].values, P["C"].values, P["V"].values
    hi = P["H"].rolling(252, min_periods=200).max().values
    val = (P["C"] * P["V"]).rolling(20, min_periods=15).mean().values
    v50 = P["V"].rolling(50, min_periods=30).mean().shift(1).values
    col = {t.replace(".NS", ""): i for i, t in enumerate(P["C"].columns)}
    E = results(); E = E[E.sym.isin(col)]
    rows = []
    for sym, kn, g, np_ in E.itertuples(index=False):
        j = col[sym]; d0 = idx.searchsorted(kn)
        if d0 < 260 or d0 + 2 >= len(idx):
            continue
        c0, c1 = C[d0 - 1, j], C[d0 + 1, j]
        if np.isnan(c0) or np.isnan(c1) or np.isnan(O[d0 + 2, j]) or c0 < 20 or val[d0 - 1, j] < 2e7:
            continue
        ear = c1 / c0 - 1 - (nif[d0 + 1] / nif[d0 - 1] - 1)
        vm = np.nansum(V[d0:d0 + 2, j]) / max(1e-9, 2 * v50[d0, j]) if v50[d0, j] > 0 else np.nan
        rows.append((d0, j, ear, vm, g, c0, c1 / hi[d0 + 1, j] if hi[d0 + 1, j] > 0 else np.nan))
    R = pd.DataFrame(rows, columns=["d0", "j", "ear", "vm", "g", "c0", "nh"])
    print(f"R| usable events {len(R)}", flush=True)

    def trades(sel, hold):
        T = []
        for d0, j, ear, c0 in sel[["d0", "j", "ear", "c0"]].itertuples(index=False):
            d0 = int(d0); j = int(j); e = d0 + 2; stopc = c0 * 0.95; px = O[e, j]; x = None
            for k in range(e, min(e + hold, len(idx) - 1)):
                if C[k, j] < stopc and not np.isnan(O[k + 1, j]):
                    x, xp = k + 1, O[k + 1, j]; break
            if x is None:
                x = min(e + hold - 1, len(idx) - 1); xp = pd.Series(C[:x + 1, j]).ffill().iloc[-1]
            T.append(dict(e=e, x=x, j=j, px=px, xp=xp, stop=0, rk=ear))
        return T

    def pt(T, a, b):
        r = np.array([t["xp"] / t["px"] - 1 - COST for t in T if a <= idx[t["e"]] <= b])
        return f"n {len(r)} avg {100 * r.mean() if len(r) else 0:+.2f}% win {100 * (r > 0).mean() if len(r) else 0:.0f}%"

    tr_a, tr_b = pd.Timestamp("2016-01-01"), pd.Timestamp("2022-12-31"); te_a, end = pd.Timestamp("2023-01-01"), idx[-1]
    l12 = end - pd.Timedelta(days=365)
    buckets = {"ALL": lambda d: d, "NEAR>=0.95": lambda d: d[d.nh >= 0.95], "MID 0.85-0.95": lambda d: d[(d.nh >= 0.85) & (d.nh < 0.95)],
               "FAR<0.85": lambda d: d[d.nh < 0.85], "NEAR+MID>=0.85": lambda d: d[d.nh >= 0.85]}
    for T_ in (0.04, 0.06):
        base = R[(R.ear >= T_) & (R.vm >= 2.0) & (R.g >= 0.20)]
        for hold in (40, 60):
            for bn, f in buckets.items():
                Tt = trades(f(base), hold)
                print(f"R| grid EAR>={int(T_ * 100)}% hold {hold} {bn} | train {pt(Tt, tr_a, tr_b)} | test {pt(Tt, te_a, end)} | last12m {pt(Tt, l12, end)}", flush=True)
    for T_ in (0.04, 0.06):
        base = R[(R.ear >= T_) & (R.vm >= 2.0) & (R.g >= 0.20)]
        for hold in (40, 60):
            for bn, f in buckets.items():
                eq, tr = portfolio(P["C"], trades(f(base), hold), COST, slots=10, equal=True, start="2016-01-01")
                report(f"PEAD EAR>={int(T_ * 100)}% hold {hold} {bn}", eq, tr)


if __name__ == "__main__":
    main()
