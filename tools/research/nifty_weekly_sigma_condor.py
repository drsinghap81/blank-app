"""Nifty weekly iron condor sized by Nifty's own weekly move (12 Dec 2026, Amritpal: "Device an option strategy around it", after
the weekly move table: typical week 1.2%, 3 weeks in 4 under 2.1%, 9 in 10 under 3%, the intraweek range ~2x the close-to-close move).
Idea: put the short strikes outside the move Nifty usually makes in a week, measured from its OWN recent weeks (so strikes widen
when weeks get rough - 2020, 2022 - and tighten when calm - 2023-25), and stand aside after a shock week (moves cluster).
Data: NSE bhavcopy Nifty weekly options + futures (branches opt-*, nearest 3 expiries, strikes +-12%), Feb 2019 -> Oct 2026.
  entry: close of the first session after the previous weekly expiry; sigma = median |weekly move| (expiry to expiry) of the last 20 weeks
  shorts: near future x (1 -/+ m x sigma), m = 1.5 / 2 / 2.5 / 3 (rounded to 50); wings: one more sigma out (also 0.5 sigma)
  exits: hold to expiry (intrinsic) | stop: close everything at the first close beyond a short strike
  filter: none | skip the week after a move bigger than 2 x sigma
  fixed-% shorts (1.5 / 2 / 2.5 / 3%) as the comparison.
Prices: close if traded, else settle. Costs: 0.5 pt + 1% of premium per leg per side. Rs per lot at today's level (25,900 x 65).
Parameters chosen on 2019-22; 2023 -> and the last 12 months reported untouched. Run locally: python ... <opt dir>"""
import glob, os, sys
import numpy as np, pandas as pd

D = sys.argv[1] if len(sys.argv) > 1 else "opt"
df = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in sorted(glob.glob(os.path.join(D, "opt_*.csv.gz")))])
df = df[(df.SYMBOL == "NIFTY") & (df.Date >= "2018-09-01")].copy()
df["PX"] = np.where(df.VOL > 0, df.CLOSE, df.SETTLE)
opt = df[df.INST == "OPT"]; fut = df[df.INST == "FUT"].sort_values(["Date", "EXPIRY"])
P = {(r.Date, r.EXPIRY, r.STRIKE, r.TYPE): r.PX for r in opt[["Date", "EXPIRY", "STRIKE", "TYPE", "PX"]].itertuples(index=False)}
NF = fut.groupby("Date").PX.first().to_dict(); days = sorted(NF)
exps = [e for e in sorted(opt.EXPIRY.unique()) if e in NF]
wk = [(a, b) for a, b in zip(exps[:-1], exps[1:]) if (b - a).days <= 8 and b >= pd.Timestamp("2019-02-01")]
mv = {b: NF[b] / NF[a] - 1 for a, b in wk}
TODAY, LOT = 25900, 65


def px(d, e, k, t, F):
    v = P.get((d, e, k, t))
    return v if v is not None else (max(k - F, 0) if t == "PE" else max(F - k, 0))


def run(m=None, fixed=None, wing=1.0, stop=False, skip=False):
    out = []
    keys = [b for _, b in wk]
    for i, (e0, e1) in enumerate(wk):
        if i < 20:
            continue
        sig = float(np.median([abs(mv[k]) for k in keys[i - 20:i]]))
        if skip and e0 in mv and abs(mv[e0]) > 2 * sig:
            continue
        dd = [d for d in days if e0 < d <= e1]
        if len(dd) < 2:
            continue
        d0 = dd[0]; F0 = NF[d0]; dist = fixed if fixed else m * sig; wd = max(50, round(F0 * wing * sig / 50) * 50)   # wings: wing x sigma (also for fixed-% shorts)
        sp, sc = round(F0 * (1 - dist) / 50) * 50, round(F0 * (1 + dist) / 50) * 50
        legs = [("PE", sp, -1), ("PE", sp - wd, 1), ("CE", sc, -1), ("CE", sc + wd, 1)]
        ent = {(t, k): px(d0, e1, k, t, F0) for t, k, _ in legs}
        cost = sum(0.5 + 0.01 * v for v in ent.values())
        xd, xF = e1, NF[e1]; final = True
        if stop:
            for d in dd[1:-1]:
                F = NF[d]
                if F <= sp or F >= sc:
                    xd, xF, final = d, F, False; break
        pnl = 0.0
        for t, k, q in legs:
            v = (max(k - xF, 0) if t == "PE" else max(xF - k, 0)) if final else px(xd, e1, k, t, xF)
            pnl += (v - ent[(t, k)]) * q
            if not final:
                cost += 0.5 + 0.01 * v
        credit = -sum(ent[(t, k)] * q for t, k, q in legs)
        out.append(dict(d=e1, rs=(pnl - cost) / F0 * TODAY * LOT, credit=credit / F0 * TODAY, wd=wd / F0 * TODAY, dist=dist))
    return pd.DataFrame(out)


def rep(lab, T):
    end = T.d.max()
    def s(a, b):
        r = T.rs[(T.d >= a) & (T.d < b)]; yrs = max((pd.Timestamp(b) - pd.Timestamp(a)).days / 365.25, 0.1)
        if not len(r):
            return "-"
        eq = r.cumsum(); dd = (eq - eq.cummax()).min()
        return f"Rs {r.sum() / yrs:+,.0f}/yr won {(r > 0).mean() * 100:.0f}% fall {dd:+,.0f}"
    print(f"R| {lab:46s} | credit {T.credit.median():4.0f} pts, wing {T.wd.median():3.0f} | 2019-22: {s('2019-01-01', '2023-01-01')} | "
          f"2023->: {s('2023-01-01', end + pd.Timedelta(days=1))} | last 12m: {s(end - pd.Timedelta(days=365), end + pd.Timedelta(days=1))} | worst week Rs {T.rs.min():+,.0f}")


print(f"R| Nifty weekly expiries {wk[0][1].date()} -> {wk[-1][1].date()}, {len(wk)} weeks")
for stop in (False, True):
    for skip in (False, True):
        tag = f"{'stop at short' if stop else 'hold'}{', skip after shock' if skip else ''}"
        for m in (1.5, 2.0, 2.5, 3.0):
            rep(f"{m} sigma shorts, 1 sigma wings, {tag}", run(m=m, stop=stop, skip=skip))
        if not skip:
            for fx in (0.015, 0.02, 0.025, 0.03):
                T = run(fixed=fx, wing=1.0, stop=stop)
                rep(f"fixed {fx * 100:.1f}% shorts, {tag}", T)
rep("2 sigma shorts, 0.5 sigma wings, hold", run(m=2.0, wing=0.5))
rep("2.5 sigma shorts, 0.5 sigma wings, hold", run(m=2.5, wing=0.5))
