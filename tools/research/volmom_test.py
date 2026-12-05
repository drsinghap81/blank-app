"""Volatility-controlled momentum on NSE (5 Dec 2026). Amritpal said "yes" to testing an idea found in a public GitHub repo
(uttamshloka/momentum-volatility-india, no licence, so this is our own code from the published rules, not theirs).
Their rules (README):
  - signal: 9-month return in the top decile among the calmest 80% of stocks by 63-day volatility;
  - the two thresholds are fixed per calendar year from PRIOR years only;
  - exit: +4% target, -2% stop or 10 trading days, whichever comes first;
  - size: a stop loses 0.5% of capital, max 15% a position; liquidity >= Rs 5 cr a day.
Their result: 2020-Aug 2026 CAGR 17.9%, max DD -23.7%; 2008-19 CAGR 4.5%, DD -27.7% (today's Nifty 500 = survivors).
Ours:
  - universe: NSE main board, today's list (also survivors), Yahoo 2005 ->;
  - entry at the signal close, exits intraday at the target/stop (if one bar touches both: stop first = pessimistic; also
    shown optimistic, their default), else the 10th close;
  - cost 0.4% round trip (our NSE swing cost);
  - signals ranked by 9-month return when cash is short;
  - their sector cap is not modelled.
Variants: as published (pessimistic / optimistic ties), no volatility filter, top-decile momentum among ALL liquid stocks
  with our 20 SMA trend check, and a random liquid stock with the same exits (baseline).
Prints R| lines: windows newest first, by year, trades, win %, avg net, worst losing run."""
import os
import sys
import time

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402

PILOT = bool(os.environ.get("PILOT"))
COST = 0.004; TGT, STP, HOLD = 0.04, 0.02, 10
RISK, CAP_POS = 0.005, 0.15
LB, VOLN = 189, 63


def load():
    u = symbols("NSE"); u = u[u.board == "main"] if "board" in u else u
    tick = sorted(u.ticker)
    if PILOT:
        tick = tick[:250]
    F = {k: {} for k in "OHLCV"}
    for i in range(0, len(tick), 200):
        ch = tick[i:i + 200]; d = None
        for _ in range(3):
            try:
                d = yf.download(ch, start="2005-01-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
            except Exception as e:  # noqa: BLE001
                print("retry", e, flush=True); time.sleep(20)
        if d is None or d.empty:
            continue
        for t in ch:
            try:
                for k, col in zip("OHLCV", ("Open", "High", "Low", "Close", "Volume")):
                    F[k][t] = d[col][t]
            except Exception:  # noqa: BLE001
                pass
        print("loaded", i + len(ch), "/", len(tick), flush=True)
    P = {k: pd.DataFrame(v) for k, v in F.items()}
    idx = P["C"].index; P = {k: v.reindex(idx) for k, v in P.items()}
    bad = (P["C"] <= 0) | (P["O"] <= 0)
    for k in P:
        P[k] = P[k].mask(bad)
    # drop days with an implausible move (bad Yahoo ticks / unadjusted splits)
    r = P["C"] / P["C"].shift(1)
    P["bad"] = (r > 1.6) | (r < 0.45)
    return P


def features(P):
    C = P["C"]
    r9 = C / C.shift(LB) - 1
    lr = np.log(C / C.shift(1)).mask(P["bad"])
    vol = lr.rolling(VOLN, min_periods=50).std()
    val = (C * P["V"]).rolling(20, min_periods=15).mean()
    sma20 = C.rolling(20).mean()
    liq = (val >= 5e7) & (C >= 20) & r9.notna() & vol.notna()
    return r9, vol, liq, sma20


def thresholds(r9, vol, liq):
    """per calendar year Y: 80th pct of volatility and 90th pct of 9-month return among the calm, from years Y-5..Y-1."""
    out = {}
    yrs = sorted(set(r9.index.year))
    for Y in yrs:
        m = (r9.index.year >= Y - 5) & (r9.index.year < Y)
        if m.sum() < 200:
            continue
        L = liq[m].values; V = vol[m].values[L]; R = r9[m].values[L]
        if len(V) < 5000:
            continue
        vt = np.nanpercentile(V, 80); calm = V <= vt
        out[Y] = (vt, np.nanpercentile(R[calm], 90), np.nanpercentile(R, 90))
    return out


def signals(kind, r9, vol, liq, sma20, C, thr, seed=0):
    S = pd.DataFrame(False, index=r9.index, columns=r9.columns)
    for Y, (vt, mt, mt_all) in thr.items():
        m = r9.index.year == Y
        if kind == "pub":
            S[m] = liq[m] & (vol[m] <= vt) & (r9[m] >= mt)
        elif kind == "novol":
            S[m] = liq[m] & (r9[m] >= mt_all)
        elif kind == "trend":
            S[m] = liq[m] & (vol[m] <= vt) & (r9[m] >= mt) & (C[m] > sma20[m]) & (sma20[m] > sma20.shift(5)[m])
        elif kind == "rand":
            rng = np.random.default_rng(seed + Y)
            S[m] = liq[m] & pd.DataFrame(rng.random((m.sum(), S.shape[1])) < 0.004, index=S.index[m], columns=S.columns)
    return S


def simulate(P, S, rank, ties="pess", start="2010-01-01", cost=None):
    cost = COST if cost is None else cost
    O, H, L, C = (P[k].values for k in "OHLC")
    idx = P["C"].index; cols = P["C"].columns
    d0 = idx.searchsorted(pd.Timestamp(start))
    Sv = S.values; Rv = rank.values
    cash = 1.0; pos = []        # [col, entry_idx, entry_px, frac_of_equity_at_entry -> shares value]
    eq = []; trades = []
    for d in range(d0, len(idx)):
        keep = []
        for p in pos:
            j, e0, px, amt = p
            ex = None
            if d > e0:
                h, l, o, c = H[d, j], L[d, j], O[d, j], C[d, j]
                if np.isnan(c):
                    ex = px * (1 + (np.nan_to_num(C[d - 1, j], nan=px) / px - 1))
                else:
                    tg, st = px * (1 + TGT), px * (1 - STP)
                    hit_s, hit_t = l <= st, h >= tg
                    if hit_s and hit_t:
                        ex = min(o, st) if ties == "pess" else max(o, tg)
                    elif hit_s:
                        ex = min(o, st)
                    elif hit_t:
                        ex = max(o, tg)
                    elif d - e0 >= HOLD:
                        ex = c
            if ex is not None:
                r = ex / px - 1 - cost
                cash += amt * (1 + r); trades.append((idx[d], r))
            else:
                keep.append(p)
        pos = keep
        # equity at close
        val = cash + sum(amt * (np.nan_to_num(C[d, j], nan=px) / px) for j, e0, px, amt in pos)
        # new entries at today's close
        cand = np.where(Sv[d])[0]
        if len(cand):
            held = {p[0] for p in pos}
            cand = [j for j in cand[np.argsort(-np.nan_to_num(Rv[d, cand], nan=-9))] if j not in held and not np.isnan(C[d, j])]
            size = min(RISK / STP, CAP_POS) * val
            for j in cand:
                if cash < size * 0.5:
                    break
                amt = min(size, cash); cash -= amt
                pos.append([j, d, C[d, j], amt])
        eq.append(val)
    return pd.Series(eq, index=idx[d0:]), pd.DataFrame(trades, columns=["d", "r"])


def stats(eq, tr, a, b):
    e = eq[(eq.index >= a) & (eq.index <= b)]
    t = tr[(tr.d >= a) & (tr.d <= b)]
    if len(e) < 20:
        return "n/a"
    yrs = (e.index[-1] - e.index[0]).days / 365.25
    cagr = (e.iloc[-1] / e.iloc[0]) ** (1 / max(yrs, 0.05)) - 1
    dd = (e / e.cummax() - 1).min()
    run = worst = 0
    for r in t.r:
        run = run + 1 if r <= 0 else 0; worst = max(worst, run)
    return (f"CAGR {cagr * 100:+.1f}% DD {dd * 100:.1f}% MAR {cagr / abs(dd) if dd else 0:.2f} trades {len(t)} "
            f"win {100 * (t.r > 0).mean() if len(t) else 0:.0f}% avg {100 * t.r.mean() if len(t) else 0:+.2f}% loss-run {worst}")


def main():
    P = load()
    r9, vol, liq, sma20 = features(P)
    thr = thresholds(r9, vol, liq)
    print("R| stocks", P["C"].shape[1], "days", len(P["C"]), "thresholds", {y: (round(v[0], 4), round(v[1], 3)) for y, v in thr.items() if y >= 2010})
    nif = yf.download("^NSEI", start="2009-06-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    end = str(P["C"].index[-1].date())
    W = [("last 12m", str((P["C"].index[-1] - pd.Timedelta(days=365)).date()), end), ("2023+", "2023-01-01", end),
         ("2020+", "2020-01-01", end), ("2016-22 (train)", "2016-01-01", "2022-12-31"), ("2010-19", "2010-01-01", "2019-12-31"),
         ("2010+", "2010-01-01", end)]
    for a_, b_ in (("2020-01-01", end), ("2010-01-01", "2019-12-31"), ("2023-01-01", end)):
        n = nif[(nif.index >= a_) & (nif.index <= b_)]
        y = (n.index[-1] - n.index[0]).days / 365.25
        print(f"R| Nifty {a_[:4]}-{b_[:4]}: CAGR {((n.iloc[-1] / n.iloc[0]) ** (1 / y) - 1) * 100:+.1f}% DD {(n / n.cummax() - 1).min() * 100:.1f}%")
    runs = [("published, stop-first ties", "pub", "pess"), ("published, target-first ties (theirs)", "pub", "opt"),
            ("published, their ties + their ~0.15% costs", "pub", "opt", 0.0015), ("no volatility filter", "novol", "pess"), ("published + rising 20 SMA", "trend", "pess"),
            ("random liquid stock, same exits", "rand", "pess")]
    for run in runs:
        name, kind, ties = run[:3]; cost = run[3] if len(run) > 3 else None
        S = signals(kind, r9, vol, liq, sma20, P["C"], thr)
        rank = r9 if kind != "rand" else pd.DataFrame(np.random.default_rng(1).random(r9.shape), index=r9.index, columns=r9.columns)
        eq, tr = simulate(P, S, rank, ties, cost=cost)
        for w, a_, b_ in W:
            print(f"R| {name} | {w}: {stats(eq, tr, a_, b_)}", flush=True)
        by = []
        for Y in range(2010, P["C"].index[-1].year + 1):
            e = eq[eq.index.year == Y]
            if len(e) > 5:
                by.append(f"{Y} {(e.iloc[-1] / e.iloc[0] - 1) * 100:+.0f}")
        print(f"R| {name} | by year: {', '.join(by[::-1])}", flush=True)


if __name__ == "__main__":
    main()
