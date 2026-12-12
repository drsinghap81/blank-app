"""Edge Scout 12 Dec 2026, P2: earnings-announcement drift on NSE (post-earnings-announcement drift, Bernard & Thomas
1989; earnings-announcement return, Brandt, Kishore, Santa-Clara & Venkatachalam 2008).

Event  : a quarterly result in data/fundq, dated by 'known' (the day it became public). d0 = first session >= known.
Growth : net profit vs the same quarter a year earlier (same consolidated/standalone basis), prior-year profit > 0.
Reaction (EAR): close(d0+1) / close(d0-1) - 1 minus Nifty over the same days (covers results out during or after hours).
Volume : volume over d0, d0+1 >= VM x 2 x its 50-day average (before d0).
Entry  : next open (d0+2). Hold HOLD sessions (exit at that close) or a close below close(d0-1) x 0.95 (next open).
Portfolio: 10 slots of 10% each, best reaction first; 0.4% round trip. Liquid only (20-day value >= Rs 2 cr, price >= 20).
Baselines: every result (no filter), a random liquid stock entered the same day with the same exit, and the opposite group
(reaction <= -T and profit down) bought long (its return shows whether the signal has a direction).
Threshold and hold are chosen on 2016-22 (train); 2023+ is reported untouched."""
import glob
import json

import numpy as np
import pandas as pd
import yfinance as yf

from es_common import PILOT, load_panel, portfolio, report, stats

COST = 0.004


def results():
    tot = {}
    for f in sorted(glob.glob("data/fundq/*.json")):
        d = json.load(open(f))
        for k, v in d.items():
            if len(v.get("q", [])) > len(tot.get(k, {}).get("q", [])):
                tot[k] = v
    ev = []
    for sym, v in tot.items():
        q = [x for x in v["q"] if x.get("np") is not None and x.get("known")]
        by = {(x["end"], x["cons"]): x for x in q}
        for x in q:
            e = pd.Timestamp(x["end"]); prev = (e - pd.DateOffset(years=1)) + pd.offsets.MonthEnd(0)
            p = by.get((prev.strftime("%Y-%m-%d"), x["cons"]))
            g = (x["np"] / p["np"] - 1) if (p and p["np"] and p["np"] > 0) else np.nan
            ev.append((sym, pd.Timestamp(x["known"]), g, x["np"]))
    return pd.DataFrame(ev, columns=["sym", "known", "g", "np"]).drop_duplicates(["sym", "known"])


def main():
    P = load_panel("NSE", start="2014-01-01", limit=300 if PILOT else None)
    idx = P["C"].index
    nif = yf.download("^NSEI", start="2014-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    nif.index = pd.to_datetime(nif.index).tz_localize(None); nif = nif.reindex(idx).ffill().values
    O, H, L, C, V = (P[k].values for k in "OHLCV")
    val = (P["C"] * P["V"]).rolling(20, min_periods=15).mean().values
    v50 = P["V"].rolling(50, min_periods=30).mean().shift(1).values
    col = {t.replace(".NS", ""): i for i, t in enumerate(P["C"].columns)}
    E = results(); E = E[E.sym.isin(col)]
    print(f"R| stocks {len(col)} results events {len(E)} to {idx[-1].date()}", flush=True)
    rows = []
    for sym, kn, g, np_ in E.itertuples(index=False):
        j = col[sym]; d0 = idx.searchsorted(kn)
        if d0 < 60 or d0 + 2 >= len(idx):
            continue
        c0, c1 = C[d0 - 1, j], C[d0 + 1, j]
        if np.isnan(c0) or np.isnan(c1) or np.isnan(O[d0 + 2, j]) or c0 < 20 or val[d0 - 1, j] < 2e7:
            continue
        ear = c1 / c0 - 1 - (nif[d0 + 1] / nif[d0 - 1] - 1)
        vm = np.nansum(V[d0:d0 + 2, j]) / max(1e-9, 2 * v50[d0, j]) if v50[d0, j] > 0 else np.nan
        rows.append((d0, j, ear, vm, g, c0))
    R = pd.DataFrame(rows, columns=["d0", "j", "ear", "vm", "g", "c0"])
    print(f"R| usable events {len(R)}; with growth known {R.g.notna().sum()}", flush=True)

    def trades(sel, hold, rand=False, seed=1):
        rng = np.random.default_rng(seed); T = []
        for d0, j, ear, c0 in sel[["d0", "j", "ear", "c0"]].itertuples(index=False):
            d0 = int(d0); j = int(j); e = d0 + 2
            stopc = c0 * 0.95
            if rand:
                ok = np.where((val[e - 1] >= 2e7) & (C[e - 1] >= 20) & ~np.isnan(O[e]))[0]
                j = int(rng.choice(ok)); stopc = C[e - 1, j] * 0.95
            px = O[e, j]; x = None
            for k in range(e, min(e + hold, len(idx) - 1)):
                if C[k, j] < stopc and k + 1 < len(idx) and not np.isnan(O[k + 1, j]):
                    x, xp = k + 1, O[k + 1, j]; break
            if x is None:
                x = min(e + hold - 1, len(idx) - 1); xp = C[x, j]
                if np.isnan(xp):
                    xp = pd.Series(C[:x + 1, j]).ffill().iloc[-1]
            T.append(dict(e=e, x=x, j=j, px=px, xp=xp, stop=0, rk=ear if not rand else rng.random()))
        return T

    def per_trade(T, a, b):
        r = np.array([t["xp"] / t["px"] - 1 - COST for t in T if a <= idx[t["e"]] <= b])
        return f"n {len(r)} avg {100 * r.mean() if len(r) else 0:+.2f}% win {100 * (r > 0).mean() if len(r) else 0:.0f}%"

    tr_a, tr_b = pd.Timestamp("2016-01-01"), pd.Timestamp("2022-12-31"); te_a, end = pd.Timestamp("2023-01-01"), idx[-1]
    # grid on train (per-trade, so the choice doesn't depend on portfolio luck)
    for T_ in (0.03, 0.04, 0.06):
        sel = R[(R.ear >= T_) & (R.vm >= 2.0) & (R.g >= 0.20)]
        for hold in (20, 40, 60):
            Tt = trades(sel, hold)
            print(f"R| grid EAR>={int(T_ * 100)}% vol2x growth>=20% hold {hold} | train {per_trade(Tt, tr_a, tr_b)} | test {per_trade(Tt, te_a, end)}", flush=True)
    for hold in (20, 40, 60):
        allT = trades(R, hold)
        print(f"R| grid ALL results hold {hold} | train {per_trade(allT, tr_a, tr_b)} | test {per_trade(allT, te_a, end)}", flush=True)
        opp = R[(R.ear <= -0.04) & (R.g < 0)]
        oT = trades(opp, hold)
        print(f"R| grid OPPOSITE (EAR<=-4%, profit down) bought long, hold {hold} | train {per_trade(oT, tr_a, tr_b)} | test {per_trade(oT, te_a, end)}", flush=True)
        nog = R[(R.ear >= 0.04) & (R.vm >= 2.0)]
        nT = trades(nog, hold)
        print(f"R| grid EAR>=4% vol2x, NO growth filter, hold {hold} | train {per_trade(nT, tr_a, tr_b)} | test {per_trade(nT, te_a, end)}", flush=True)
    # portfolios for every grid cell (so the plateau is visible), plus baselines
    for T_ in (0.03, 0.04, 0.06):
        sel = R[(R.ear >= T_) & (R.vm >= 2.0) & (R.g >= 0.20)]
        for hold in (20, 40, 60):
            eq, tr = portfolio(P["C"], trades(sel, hold), COST, slots=10, equal=True, start="2016-01-01")
            report(f"PEAD EAR>={int(T_ * 100)}% hold {hold}", eq, tr)
    for hold in (40,):
        sel = R[(R.ear >= 0.04) & (R.vm >= 2.0) & (R.g >= 0.20)]
        for sd in (1, 2, 3):
            eq, tr = portfolio(P["C"], trades(sel, hold, rand=True, seed=sd), COST, slots=10, equal=True, start="2016-01-01")
            report(f"RANDOM stock same days hold {hold} seed{sd}", eq, tr)
        eq, tr = portfolio(P["C"], trades(R.assign(ear=np.random.default_rng(5).random(len(R))), hold), COST, slots=10, equal=True, start="2016-01-01")
        report(f"ALL results, random pick, hold {hold}", eq, tr)
    n = yf.download("^NSEI", start="2016-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    n.index = pd.to_datetime(n.index).tz_localize(None)
    report("Nifty 50", n, pd.DataFrame(columns=["d", "r", "R"]))


if __name__ == "__main__":
    main()
