"""Pulse inside the rotation colours (1 Dec 2026, Amritpal: "think that how can we use pulse in colors, quarterly or monthly or weekly"
-> "yes" to a pilot).

Colour = the tracker sector index vs Nifty 50 at a Friday close (weekly app formulas: RS-ratio 10-week avg, momentum 3-week avg).
Pulse = the sector's own breadth, rebuilt from its member stocks (today's approximate Nifty 500 sets - survivorship bias), with the
app's trending rule (tools/group_pulse.py): weighted RPI > 100 (mean of 10 / 63 / 126-day return vs Nifty x 100), EMA 9 > EMA 21,
close > SMA 150 rising over 20 days, close >= 75% of the 52-week high; liquid stocks only (60-day median value >= Rs 2 cr, price >= 50).
Pulse 1W / 1M / 1Q = share of trending stock-days over the last 5 / 21 / 63 sessions.
Lane (the app's / 8 Nov test's): strong / weak = 1M Pulse in the top / bottom 40% of the sectors that week; building = 1W > 1M > 1Q
and 1W - 1Q >= 10; fading = the reverse; else steady. Lanes: Building, Steady (strong, not building/fading), Fading, Weak rising
(weak + building), Weak (other).
Result = the sector's return vs Nifty 50 from that Friday close to 13 weeks later (also 4 weeks), per colour x lane, and for the
re-entry (Weakening -> Leading) by lane. Baseline = every sector-week. Periods: last 2 years (pilot); FULL=1 adds 2023+ and 2017+.
Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
from sector_rrg import NAMES  # noqa: E402
from sector_weights import nse_members  # noqa: E402

Q_ = {"L": "Green", "W": "Amber", "G": "Red", "I": "Blue"}


def quads(W, B):
    rs = 100 * W.div(B, axis=0); ratio = 100 * rs / rs.rolling(10).mean(); mom = (100 * ratio / ratio.shift(1)).rolling(3).mean()
    q = np.where((ratio >= 100) & (mom >= 100), "L", np.where(ratio >= 100, "W", np.where(mom < 100, "G", "I")))
    return pd.DataFrame(q, index=W.index, columns=W.columns).where(ratio.notna() & mom.notna())


def main():
    I = pd.read_csv("data/scan/index_ohlcv.csv.gz", parse_dates=["Date"]).pivot_table(index="Date", columns="INDEX", values="Close").sort_index()
    M, _mc, _u = nse_members(); inv = {v: k for k, v in NAMES.items()}
    secs = [k for k in NAMES if k in I.columns]
    want = set().union(*M.values())
    P = {s: x for s, x in AC.load().items() if s in want}
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(C.index)
    C = C[C.index >= "2015-06-01"]; V = V.reindex(C.index)
    nif = I["NIFTY 50"].reindex(C.index).ffill()
    rpi = lambda k: 100 * (C / C.shift(k)).div(nif / nif.shift(k), axis=0)  # noqa: E731
    wr = (rpi(10) + rpi(63) + rpi(126)) / 3
    e9, e21, s150 = C.ewm(span=9, adjust=False).mean(), C.ewm(span=21, adjust=False).mean(), C.rolling(150).mean()
    trend = (wr > 100) & (e9 > e21) & (C > s150) & (s150 > s150.shift(20)) & (C >= 0.75 * C.rolling(250, min_periods=120).max())
    liq = ((C * V).rolling(60, min_periods=40).median() >= 2e7) & (C >= 50)
    tr = trend.where(liq).astype(float)                                    # NaN when not liquid
    pul = {}
    for nm, mem in M.items():
        ix = inv.get(nm); cols = [s for s in mem if s in tr.columns]
        if ix not in secs or len(cols) < 3:
            continue
        t = tr[cols]
        pul[ix] = {w: 100 * t.rolling(w, min_periods=w // 2).sum().sum(axis=1) / t.notna().rolling(w, min_periods=w // 2).sum().sum(axis=1).replace(0, np.nan)
                   for w in (5, 21, 63)}
    keys = list(pul)
    Wk = C.resample("W-FRI").last().index
    P1W = pd.DataFrame({k: pul[k][5] for k in keys}).reindex(Wk, method="ffill")
    P1M = pd.DataFrame({k: pul[k][21] for k in keys}).reindex(Wk, method="ffill")
    P1Q = pd.DataFrame({k: pul[k][63] for k in keys}).reindex(Wk, method="ffill")
    IW = I.resample("W-FRI").last(); NW = IW["NIFTY 50"]
    SQ = quads(IW[keys], NW).reindex(Wk)
    rel = IW[keys].div(NW, axis=0).reindex(Wk)
    rk = P1M.rank(axis=1, pct=True)
    rows = []
    for k in keys:
        for i in range(1, len(Wk) - 1):
            d = Wk[i]; q = SQ.at[d, k]; pq = SQ[k].iloc[i - 1]
            w, m, qq, r = P1W.at[d, k], P1M.at[d, k], P1Q.at[d, k], rk.at[d, k]
            if pd.isna(q) or pd.isna(w) or pd.isna(m) or pd.isna(qq) or pd.isna(r):
                continue
            bld = w > m > qq and w - qq >= 10; fad = w < m < qq and qq - w >= 10
            lane = ("Weak rising" if bld else "Weak") if r <= 0.4 else "Building" if bld else "Fading" if fad else "Steady" if r >= 0.6 else ("Mid rising" if bld else "Mid")
            f4 = rel[k].iloc[i + 4] / rel[k].iloc[i] - 1 if i + 4 < len(Wk) else np.nan
            f13 = rel[k].iloc[i + 13] / rel[k].iloc[i] - 1 if i + 13 < len(Wk) else np.nan
            rows.append(dict(k=k, d=d, q=q, re=(q == "L" and pq == "W"), lane=lane, f4=f4 * 100 if pd.notna(f4) else np.nan, f13=f13 * 100 if pd.notna(f13) else np.nan))
    T = pd.DataFrame(rows)
    last = T.d.max()
    full = bool(os.environ.get("FULL"))
    pers = [(last - pd.DateOffset(years=2), "last 2y")] + ([(pd.Timestamp("2023-01-01"), "2023+"), (pd.Timestamp("2017-01-01"), "2017+")] if full else [])
    print(f"R| sectors {len(keys)}, weeks {Wk[0].date()} -> {last.date()} (13-week results need the week 13 weeks later)", flush=True)
    lanes = ("Building", "Steady", "Fading", "Mid rising", "Mid", "Weak rising", "Weak")
    for a, lab in pers:
        Z = T[T.d >= a]
        print(f"R| ---- {lab}: baseline every sector-week 4wk {Z.f4.mean():+.2f} | 13wk {Z.f13.mean():+.2f} (n {Z.f13.notna().sum()})", flush=True)
        for q in ("L", "W", "I", "G"):
            zq = Z[Z.q == q]
            cells = []
            for ln in lanes:
                z = zq[zq.lane == ln].f13.dropna()
                if len(z) >= 5:
                    cells.append(f"{ln} {z.mean():+.2f} ({len(z)}, {(z > 0).mean() * 100:.0f}%)")
            print(f"R| {Q_[q]:5} all {zq.f13.mean():+.2f} ({zq.f13.notna().sum()}) | " + " | ".join(cells), flush=True)
        zr = Z[Z.re]
        print(f"R| Re-entry all {zr.f13.mean():+.2f} ({zr.f13.notna().sum()}) | " + " | ".join(
            f"{ln} {zr[zr.lane == ln].f13.mean():+.2f} ({zr[zr.lane == ln].f13.notna().sum()})" for ln in lanes if zr[zr.lane == ln].f13.notna().sum() >= 3), flush=True)
        # broad vs narrow summary
        broad = Z.lane.isin(["Building", "Steady"]); narrow = Z.lane.isin(["Fading", "Weak", "Mid"])
        for q in ("L", "I"):
            b = Z[(Z.q == q) & broad].f13.dropna(); n_ = Z[(Z.q == q) & narrow].f13.dropna()
            print(f"R| {Q_[q]:5} broad (Building/Steady) {b.mean():+.2f} ({len(b)}) vs narrow (Fading/Mid/Weak) {n_.mean():+.2f} ({len(n_)}) | 4wk {Z[(Z.q == q) & broad].f4.mean():+.2f} vs {Z[(Z.q == q) & narrow].f4.mean():+.2f}", flush=True)


if __name__ == "__main__":
    main()
