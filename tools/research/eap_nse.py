"""Edge Scout 14 Dec 2026, P1: earnings-announcement premium (run-up into results) on NSE.
Frazzini & Lamont (2007); Barber, De George, Lehavy & Trueman (2013): stocks earn more in the days around their
scheduled results. Public, published anomaly; no rules of any live system.

Event : a quarterly result in data/fundq dated by 'known'; d0 = first session >= known.
Trade : buy at the close of d0-K (K = 2, 3, 5, 10), sell at the close of d0+1 (holds the results reaction).
Filters: ALL liquid (20-day value >= Rs 2 cr, price >= 20); PREV = last quarter's reaction beat Nifty;
         TREND = close > SMA50 > SMA200 at entry; BOTH.
Costs  : 0.4% round trip. Portfolio 10 slots x 10%, random order. Baseline: a random liquid stock, same days.
K and the filter are chosen on 2016-22 per trade; 2023+ is untouched. Indian listing rules make the board-meeting date
public at least 2 working days ahead, so K >= 3 is the honest live version."""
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
    C = P["C"].values
    val = (P["C"] * P["V"]).rolling(20, min_periods=15).mean().values
    s50 = P["C"].rolling(50, min_periods=50).mean().values
    s200 = P["C"].rolling(200, min_periods=200).mean().values
    col = {t.replace(".NS", ""): i for i, t in enumerate(P["C"].columns)}
    E = results(); E = E[E.sym.isin(col)].sort_values(["sym", "known"])
    print(f"R| stocks {len(col)} results events {len(E)} to {idx[-1].date()}", flush=True)
    rows = []; prev_ear = {}
    for sym, kn, g, np_ in E.itertuples(index=False):
        j = col[sym]; d0 = int(idx.searchsorted(kn))
        if d0 < 220 or d0 + 1 >= len(idx):
            continue
        c0, c1 = C[d0 - 1, j], C[d0 + 1, j]
        ear = (c1 / c0 - 1 - (nif[d0 + 1] / nif[d0 - 1] - 1)) if np.isfinite(c0) and np.isfinite(c1) else np.nan
        pe = prev_ear.get(sym, np.nan); prev_ear[sym] = ear
        for K in (2, 3, 5, 10):
            e = d0 - K
            ce = C[e, j]
            if not (np.isfinite(ce) and np.isfinite(c1)) or ce < 20 or not (val[e, j] >= 2e7):
                continue
            r = c1 / ce - 1 - COST
            ab = r + COST - (nif[d0 + 1] / nif[e] - 1)
            trend = bool(ce > s50[e, j] > s200[e, j]) if np.isfinite(s200[e, j]) else False
            rows.append((K, d0, e, j, r, ab, pe > 0 if np.isfinite(pe) else False, trend, ce, c1))
    R = pd.DataFrame(rows, columns=["K", "d0", "e", "j", "r", "ab", "prev", "trend", "ce", "c1"])
    R["date"] = idx[R.e.values]
    tr_a, tr_b = pd.Timestamp("2016-01-01"), pd.Timestamp("2022-12-31"); te_a, end = pd.Timestamp("2023-01-01"), idx[-1]
    l12 = end - pd.Timedelta(days=365)
    filt = {"ALL": lambda d: d, "PREV": lambda d: d[d.prev], "TREND": lambda d: d[d.trend], "BOTH": lambda d: d[d.prev & d.trend]}

    def pt(d, a, b):
        x = d[(d.date >= a) & (d.date <= b)]
        return f"n {len(x)} avg {100 * x.r.mean() if len(x) else 0:+.2f}% vsNifty {100 * x.ab.mean() if len(x) else 0:+.2f}% win {100 * (x.r > 0).mean() if len(x) else 0:.0f}%"

    best = None
    for K in (2, 3, 5, 10):
        for fn, f in filt.items():
            d = f(R[R.K == K])
            tr = d[(d.date >= tr_a) & (d.date <= tr_b)].r.mean()
            print(f"R| grid K{K} {fn} | train {pt(d, tr_a, tr_b)} | test {pt(d, te_a, end)} | last12m {pt(d, l12, end)}", flush=True)
            if K >= 3 and (best is None or tr > best[0]):
                best = (tr, K, fn)
    print(f"R| chosen on train (K>=3): K{best[1]} {best[2]}", flush=True)
    rng = np.random.default_rng(7)

    def trades(d, rand=False, seed=1):
        rg = np.random.default_rng(seed); T = []
        for e, d0, j, ce in d[["e", "d0", "j", "ce"]].itertuples(index=False):
            e = int(e); x = int(d0) + 1; j = int(j); px = ce
            if rand:
                ok = np.where((val[e] >= 2e7) & (C[e] >= 20) & np.isfinite(C[x]))[0]
                j = int(rg.choice(ok)); px = C[e, j]
            T.append(dict(e=e, x=x, j=j, px=px, xp=C[x, j], stop=0, rk=rng.random()))
        return T
    # portfolio for every K with the chosen filter and ALL, plus random baselines for the chosen cell
    for K in (2, 3, 5, 10):
        for fn in sorted({best[2], "ALL"}):
            eq, tr = portfolio(P["C"], trades(filt[fn](R[R.K == K])), COST, slots=10, equal=True, start="2016-01-01")
            report(f"EAP K{K} {fn}", eq, tr)
    d = filt[best[2]](R[R.K == best[1]])
    for sd in (1, 2, 3):
        eq, tr = portfolio(P["C"], trades(d, rand=True, seed=sd), COST, slots=10, equal=True, start="2016-01-01")
        report(f"RANDOM stock same days K{best[1]} seed{sd}", eq, tr)
    n = yf.download("^NSEI", start="2016-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    n.index = pd.to_datetime(n.index).tz_localize(None)
    report("Nifty 50", n, pd.DataFrame(columns=["d", "r", "R"]))


if __name__ == "__main__":
    main()
