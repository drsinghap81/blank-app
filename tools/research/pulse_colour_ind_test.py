"""Pulse + rotation colour at INDUSTRY level, and quarterly Pulse (1 Dec 2026, Amritpal: "we are missing something, can you [check]
community pulse on ridewinners or see quarterly pulse works").

Why: the sector-level pilot (pulse_colour_test.py) used 25 broad NSE indices; Pulse's tested edge (8 Nov) was at industry-group level,
and RideWinners works on ~170 micro-groups. Here: NSE basic industries (group_pulse.json 'nse' rows, today's members - survivorship),
each an equal-weight index of its liquid members (daily returns clipped +/-20%), >= 4 liquid members that week.
Colour = that group index vs Nifty 50, weekly app formulas. Pulse 1W / 1M / 1Q = share of trending stock-days (app rule) over
5 / 21 / 63 sessions. Result = group return vs Nifty 50 over the next 13 weeks (and 4).
Checks: (1) quarterly vs monthly vs weekly Pulse alone - top 20% vs bottom 20% of groups each week; (2) colour x quarterly Pulse level
(top / middle / bottom 40-20-40); (3) colour x lane (Building / Steady / Fading / Weak rising / Weak, lanes on 1M level as in the app);
(4) re-entry by quarterly level. Periods: last 2y, 2023+, 2017+. Prints R| lines."""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402

Q_ = {"L": "Green", "W": "Amber", "G": "Red", "I": "Blue"}


def quads(W, B):
    rs = 100 * W.div(B, axis=0); ratio = 100 * rs / rs.rolling(10).mean(); mom = (100 * ratio / ratio.shift(1)).rolling(3).mean()
    q = np.where((ratio >= 100) & (mom >= 100), "L", np.where(ratio >= 100, "W", np.where(mom < 100, "G", "I")))
    return pd.DataFrame(q, index=W.index, columns=W.columns).where(ratio.notna() & mom.notna())


def main():
    I = pd.read_csv("data/scan/index_ohlcv.csv.gz", parse_dates=["Date"]).pivot_table(index="Date", columns="INDEX", values="Close").sort_index()
    G = json.load(open("data/scan/group_pulse.json"))
    GM = {r["basic"]: [m["symbol"] for m in r["members"]] for r in G["nse"]["rows"]}
    want = set().union(*GM.values())
    P = {s: x for s, x in AC.load().items() if s in want}
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(C.index)
    C = C[C.index >= "2015-06-01"]; V = V.reindex(C.index)
    nif = I["NIFTY 50"].reindex(C.index).ffill()
    rpi = lambda k: 100 * (C / C.shift(k)).div(nif / nif.shift(k), axis=0)  # noqa: E731
    wr = (rpi(10) + rpi(63) + rpi(126)) / 3
    e9, e21, s150 = C.ewm(span=9, adjust=False).mean(), C.ewm(span=21, adjust=False).mean(), C.rolling(150).mean()
    trend = (wr > 100) & (e9 > e21) & (C > s150) & (s150 > s150.shift(20)) & (C >= 0.75 * C.rolling(250, min_periods=120).max())
    liq = ((C * V).rolling(60, min_periods=40).median() >= 2e7) & (C >= 50)
    tr = trend.where(liq).astype(float)
    R1 = (C / C.shift(1) - 1).clip(-0.2, 0.2)
    IX, NL, PW = {}, {}, {5: {}, 21: {}, 63: {}}
    for g, mem in GM.items():
        cols = [s for s in mem if s in C.columns]
        if len(cols) < 4:
            continue
        lq = liq[cols].shift(1, fill_value=False)
        IX[g] = (1 + R1[cols].where(lq).mean(axis=1).fillna(0)).cumprod()
        NL[g] = lq.sum(axis=1)
        t = tr[cols]
        for w in PW:
            PW[w][g] = 100 * t.rolling(w, min_periods=w // 2).sum().sum(axis=1) / t.notna().rolling(w, min_periods=w // 2).sum().sum(axis=1).replace(0, np.nan)
    keys = list(IX)
    Wk = C.resample("W-FRI").last().index
    IXW = pd.DataFrame(IX).resample("W-FRI").last().reindex(Wk)
    NW = nif.resample("W-FRI").last().reindex(Wk)
    SQ = quads(IXW, NW)
    rel = IXW.div(NW, axis=0)
    P1W, P1M, P1Q = (pd.DataFrame(PW[w]).reindex(Wk, method="ffill") for w in (5, 21, 63))
    NLW = pd.DataFrame(NL).reindex(Wk, method="ffill")
    ok = NLW >= 4
    P1W, P1M, P1Q = P1W.where(ok), P1M.where(ok), P1Q.where(ok)
    rkM, rkQ, rkW = P1M.rank(axis=1, pct=True), P1Q.rank(axis=1, pct=True), P1W.rank(axis=1, pct=True)
    F13 = (rel.shift(-13) / rel - 1) * 100; F4 = (rel.shift(-4) / rel - 1) * 100
    rows = []
    for i in range(1, len(Wk)):
        d = Wk[i]
        for k in keys:
            q = SQ.at[d, k]; w, m, qq = P1W.at[d, k], P1M.at[d, k], P1Q.at[d, k]
            if pd.isna(q) or pd.isna(w) or pd.isna(m) or pd.isna(qq):
                continue
            r = rkM.at[d, k]; bld = w > m > qq and w - qq >= 10; fad = w < m < qq and qq - w >= 10
            lane = ("Weak rising" if bld else "Weak") if r <= 0.4 else "Building" if bld else "Fading" if fad else "Steady" if r >= 0.6 else "Mid"
            rows.append(dict(k=k, d=d, q=q, re=(q == "L" and SQ[k].iloc[i - 1] == "W"), lane=lane, rq=rkQ.at[d, k], rm=r, rw=rkW.at[d, k],
                             f4=F4.at[d, k], f13=F13.at[d, k]))
    T = pd.DataFrame(rows)
    last = T.d.max()
    print(f"R| industries {len(keys)}, sector-weeks {len(T)}, {T.d.min().date()} -> {last.date()}", flush=True)
    lanes = ("Building", "Steady", "Fading", "Mid", "Weak rising", "Weak")
    lev = lambda x: "Q-high" if x >= 0.6 else "Q-low" if x <= 0.4 else "Q-mid"  # noqa: E731
    T["qlev"] = T.rq.map(lev)
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2023-01-01"), "2023+"), (pd.Timestamp("2017-01-01"), "2017+")):
        Z = T[T.d >= a]
        print(f"R| ---- {lab}: baseline 4wk {Z.f4.mean():+.2f} | 13wk {Z.f13.mean():+.2f} (n {Z.f13.notna().sum()})", flush=True)
        for nm, col in (("weekly", "rw"), ("monthly", "rm"), ("quarterly", "rq")):
            hi, lo = Z[Z[col] >= 0.8], Z[Z[col] <= 0.2]
            print(f"R|   Pulse {nm:9} top 20% 13wk {hi.f13.mean():+.2f} ({(hi.f13 > 0).mean() * 100:.0f}%) | bottom 20% {lo.f13.mean():+.2f} | spread {hi.f13.mean() - lo.f13.mean():+.2f} "
                  f"| 4wk spread {hi.f4.mean() - lo.f4.mean():+.2f}", flush=True)
        for q in ("L", "W", "I", "G"):
            zq = Z[Z.q == q]
            ql = " | ".join(f"{v} {zq[zq.qlev == v].f13.mean():+.2f} ({zq[zq.qlev == v].f13.notna().sum()})" for v in ("Q-high", "Q-mid", "Q-low"))
            ln = " | ".join(f"{v} {zq[zq.lane == v].f13.mean():+.2f} ({zq[zq.lane == v].f13.notna().sum()})" for v in lanes if zq[zq.lane == v].f13.notna().sum() >= 10)
            print(f"R|   {Q_[q]:5} all {zq.f13.mean():+.2f} | quarterly: {ql}", flush=True)
            print(f"R|   {Q_[q]:5} lanes: {ln}", flush=True)
        zr = Z[Z.re]
        print(f"R|   Re-entry all {zr.f13.mean():+.2f} ({zr.f13.notna().sum()}) | " + " | ".join(
            f"{v} {zr[zr.qlev == v].f13.mean():+.2f} ({zr[zr.qlev == v].f13.notna().sum()})" for v in ("Q-high", "Q-mid", "Q-low")), flush=True)


if __name__ == "__main__":
    main()
