"""11 Dec 2026 (Amritpal: "Can you try different combinations of this long short, short long, booking timings").
Follows dip_hedge_overlay.py (5 rules, all losing). Grid, both ways round:
  LONG base (monthly long future held) + SHORT weekly synthetic on dips, and
  SHORT base (monthly short future held) + LONG weekly synthetic on rallies (mirror rules).
Overlay ON triggers (mirrored for the short base): close below the 10 / 20 / 50-day average; close 1 / 2 / 3 / 5% off the 20-day high;
Top Bottom sell (buy) signal.  BOOK: bounce of 1 / 2 / 3 / 5% off the best close since on; close back above the 10 / 20-day average;
after 3 / 5 / 10 sessions; target: a further 2 / 4% move in the overlay's favour.  Optional overlay stop: cut if price moves 2% against it.
Size: overlay = 50% or 100% of the base.  Costs and carry as dip_hedge_overlay (6 pts open+close, 6 pts per weekly roll, carry 6.5%/yr:
a long earns it, a short pays it).  Choose on 2015-2022, report 2023+ and the last 12 months untouched.  Per lot of 65.
How many variants were tried is printed (expect some to look good by chance)."""
import itertools
import os
import sys
import numpy as np
import pandas as pd
import yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
import topbottom_backtest as tbb  # noqa: E402
LOT, OC, ROLL = 65, 6.0, 6.0
y = yf.download("^NSEI", start="2014-01-01", progress=False, auto_adjust=False)
y.columns = [cc[0] if isinstance(cc, tuple) else cc for cc in y.columns]; y.index = pd.to_datetime(y.index).tz_localize(None)
x = y[["Open", "High", "Low", "Close"]].dropna(); idx = x.index; c = x.Close.to_numpy(float); n = len(c)
gapd = np.r_[0, np.diff(idx.values).astype("timedelta64[D]").astype(int)]
d = np.r_[0, np.diff(c)] + np.r_[0, c[:-1]] * 0.065 / 365 * gapd          # a held LONG future's daily points
tue = np.array([t.weekday() == 1 for t in idx])
MA = {k: pd.Series(c).rolling(k).mean().to_numpy() for k in (10, 20, 50)}
HI = pd.Series(c).rolling(20).max().to_numpy(); LO = pd.Series(c).rolling(20).min().to_numpy()
t = tbb.run_live(x, tbb.Params(buffer_pct=0, buffer_pts=12, event_exit=False, day_sl_pct=1, max_sl_pct=2, be_pct=2, gap_pct=1))
TBS = {s: np.zeros(n, bool) for s in ("SELL", "BUY")}
for _, r in t.iterrows():
    i0 = idx.searchsorted(pd.Timestamp(r.EntryDate)); i1 = idx.searchsorted(pd.Timestamp(r.ExitDate)) if pd.notna(r.ExitDate) else n - 1
    TBS[r.Side][i0:i1] = True


def run(base, on_rule, book, stop, size):
    """base +1 = long future held, overlay short; base -1 = short future held, overlay long. -> daily overlay points, number of overlays"""
    s = -base                                         # overlay side
    on = np.zeros(n, bool); active = False; best = ent = 0.0; i0 = 0; k = 0
    for i in range(55, n):
        p = c[i]
        if active:
            best = min(best, p) if s < 0 else max(best, p)
            gain = (p - ent) / ent * s  # overlay's % in its favour
            off = False
            if stop and gain <= -stop:
                off = True
            elif book[0] == "B":
                off = (p - best) / best >= book[1] if s < 0 else (best - p) / best >= book[1]
            elif book[0] == "MA":
                off = (p > MA[book[1]][i]) if s < 0 else (p < MA[book[1]][i])
            elif book[0] == "D":
                off = i - i0 >= book[1]
            elif book[0] == "T":
                off = gain >= book[1]
            if off:
                active = False
        else:
            if on_rule[0] == "MA":
                go = (p < MA[on_rule[1]][i]) if s < 0 else (p > MA[on_rule[1]][i])
            elif on_rule[0] == "DD":
                go = (p <= HI[i] * (1 - on_rule[1])) if s < 0 else (p >= LO[i] * (1 + on_rule[1]))
            else:
                go = TBS["SELL" if s < 0 else "BUY"][i]
            if go:
                active = True; best = ent = p; i0 = i; k += 1
        on[i] = active
    held = np.r_[False, on[:-1]]
    ov = size * (s * d * held - ROLL * (held & tue))
    starts = np.r_[False, on[1:] & ~on[:-1]]
    ov -= size * OC * starts
    return ov


def yr(a, m):
    return a[m].sum() / max(0.5, (idx[m][-1] - idx[m][0]).days / 365.25)


TR = (idx >= "2015-01-01") & (idx < "2023-01-01"); TE = idx >= "2023-01-01"; L1 = idx >= idx[-1] - pd.DateOffset(years=1)
ONS = [("MA", 10), ("MA", 20), ("MA", 50), ("DD", 0.01), ("DD", 0.02), ("DD", 0.03), ("DD", 0.05), ("TB", 0)]
BOOKS = [("B", 0.01), ("B", 0.02), ("B", 0.03), ("B", 0.05), ("MA", 10), ("MA", 20), ("D", 3), ("D", 5), ("D", 10), ("T", 0.02), ("T", 0.04)]
rows = []
for base, on_r, bk, stp, sz in itertools.product((1, -1), ONS, BOOKS, (0, 0.02), (0.5, 1.0)):
    ov = run(base, on_r, bk, stp, sz); tot = base * d + ov
    def dd(a, m):
        e = np.cumsum(a[m]); return (e - np.maximum.accumulate(np.maximum(e, 0))).min()
    rows.append(dict(base="LONG" if base > 0 else "SHORT", on=f"{on_r[0]}{on_r[1]}", book=f"{bk[0]}{bk[1]}", stop=stp, size=sz,
                     ov_tr=yr(ov, TR), ov_te=yr(ov, TE), ov_1y=yr(ov, L1), tot_tr=yr(tot, TR), tot_te=yr(tot, TE), dd_tr=dd(tot, TR), dd_te=dd(tot, TE)))
R = pd.DataFrame(rows)
for b in ("LONG", "SHORT"):
    base_tr = yr(d if b == "LONG" else -d, TR); base_te = yr(d if b == "LONG" else -d, TE)
    def dd0(m):
        a = d if b == "LONG" else -d; e = np.cumsum(a[m]); return (e - np.maximum.accumulate(np.maximum(e, 0))).min()
    X = R[R.base == b]
    a0 = d if b == "LONG" else -d
    print(f"R| {b} reference: half a lot held all along = 2015-22 {yr(a0, TR) / 2:+.0f} (fall {dd0(TR) / 2:+.0f}), 2023+ {yr(a0, TE) / 2:+.0f} (fall {dd0(TE) / 2:+.0f}) | "
          f"base return per point of worst fall: 2015-22 {yr(a0, TR) / -dd0(TR):.2f}, 2023+ {yr(a0, TE) / -dd0(TE):.2f}", flush=True)
    X = X.assign(rf_tr=X.tot_tr / -X.dd_tr, rf_te=X.tot_te / -X.dd_te)
    print(f"R| {b}: variants whose combined return per point of worst fall beats the base in 2015-22: {(X.rf_tr > yr(a0, TR) / -dd0(TR)).sum()}, in 2023+: {(X.rf_te > yr(a0, TE) / -dd0(TE)).sum()}, both: "
          f"{((X.rf_tr > yr(a0, TR) / -dd0(TR)) & (X.rf_te > yr(a0, TE) / -dd0(TE))).sum()}", flush=True)
    print(f"R| ===== {b} base alone: 2015-22 {base_tr:+.0f} pts/yr (worst fall {dd0(TR):+.0f}) | 2023+ {base_te:+.0f} pts/yr (worst fall {dd0(TE):+.0f})", flush=True)
    print(f"R| {b}: {len(X)} variants | overlay positive 2015-22: {(X.ov_tr > 0).sum()} | positive 2023+: {(X.ov_te > 0).sum()} | positive in BOTH: {((X.ov_tr > 0) & (X.ov_te > 0)).sum()} | "
          f"median overlay 2015-22 {X.ov_tr.median():+.0f}, 2023+ {X.ov_te.median():+.0f} pts/yr", flush=True)
    for _, r in X.sort_values("rf_tr", ascending=False).head(8).iterrows():
        print(f"R| {b} best return-per-fall 2015-22 | on {r.on:7s} book {r.book:6s} stop {r.stop:.2f} size {r['size']:.1f} | 2015-22 {r.tot_tr:+.0f}/yr fall {r.dd_tr:+.0f} ratio {r.rf_tr:.2f} -> "
              f"2023+ {r.tot_te:+.0f}/yr fall {r.dd_te:+.0f} ratio {r.rf_te:.2f} | overlay last 1y {r.ov_1y:+.0f}", flush=True)
    for _, r in X.sort_values("ov_tr", ascending=False).head(12).iterrows():
        print(f"R| {b} top by 2015-22 | on {r.on:7s} book {r.book:6s} stop {r.stop:.2f} size {r['size']:.1f} | overlay 2015-22 {r.ov_tr:+5.0f} (Rs {r.ov_tr * LOT:+,.0f}/yr) -> 2023+ {r.ov_te:+5.0f} "
              f"(Rs {r.ov_te * LOT:+,.0f}/yr), last 1y {r.ov_1y:+5.0f} | combined 2015-22 {r.tot_tr:+.0f} (fall {r.dd_tr:+.0f}), 2023+ {r.tot_te:+.0f} (fall {r.dd_te:+.0f})", flush=True)
    G = X.groupby("book").ov_te.median().sort_values(ascending=False)
    print(f"R| {b} median overlay 2023+ by BOOKING rule: " + ", ".join(f"{k} {v:+.0f}" for k, v in G.items()), flush=True)
    G = X.groupby("on").ov_te.median().sort_values(ascending=False)
    print(f"R| {b} median overlay 2023+ by ON rule: " + ", ".join(f"{k} {v:+.0f}" for k, v in G.items()), flush=True)
