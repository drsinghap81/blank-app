"""Nifty weekly "calendar ratio" batman (12 Dec 2026, Amritpal: "What about weekly but calendar ratios", after nifty_batman.py).
Each week, at the close of the session after the previous weekly expiry:
  BUY  1 call a% in the money and 1 put a% in the money in a LATER expiry (the next week's, or the one after)
  SELL 2 calls and 2 puts b% out of the money in THIS week's expiry
  optional wings: BUY 1 call / put c% beyond the shorts in this week's expiry
At this week's expiry: the shorts (and wings) settle at intrinsic; the longs are sold at their close that day. New set each week.
Data: NSE bhavcopy Nifty weekly options + futures (branches opt-*: nearest 3 expiries, strikes +-12%), Feb 2019 -> Dec 2026.
Prices: close if traded, else settle. Costs: 0.5 pt + 1% of premium a leg per side. Rs per set at today's level (25,900 x 65).
Run locally: python nifty_batman_calendar.py <opt dir>"""
import glob, os, sys
import numpy as np, pandas as pd
TODAY, LOT = 25900, 65
D = sys.argv[1]
df = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in sorted(glob.glob(os.path.join(D, "opt_*.csv.gz")))])
df = df[(df.SYMBOL == "NIFTY") & (df.Date >= "2010-01-01")].copy(); df["PX"] = np.where(df.VOL > 0, df.CLOSE, df.SETTLE)
o = df[df.INST == "OPT"]; f = df[df.INST == "FUT"].sort_values(["Date", "EXPIRY"])
P = {(r.Date, r.EXPIRY, r.STRIKE, r.TYPE): r.PX for r in o[["Date", "EXPIRY", "STRIKE", "TYPE", "PX"]].itertuples(index=False)}
NF = f.groupby("Date").PX.first().to_dict(); days = sorted(NF)
EX = o.groupby("Date").EXPIRY.apply(lambda s: sorted(s.unique())).to_dict()
exps = [e for e in sorted(o.EXPIRY.unique()) if e in NF]


def run(a, b, c, far):
    out = []
    for e0, e in zip(exps[:-1], exps[1:]):
        if e.month == e0.month or (e - e0).days < 20:
            continue                                         # monthly expiries; enter ~21 days before
        dd = [d for d in days if 0 < (e - d).days <= 21]
        if not dd:
            continue
        d0 = dd[0]; F0 = NF[d0]; ex = [x for x in EX.get(d0, []) if x > e]
        if len(ex) < far:
            continue
        L = ex[far - 1]; step = 100 if d0 >= pd.Timestamp('2016-01-01') else 50; r = lambda x: round(x / step) * step  # noqa: E731
        legs = [(L, "CE", r(F0 * (1 - a)), 1), (L, "PE", r(F0 * (1 + a)), 1), (e, "CE", r(F0 * (1 + b)), -2), (e, "PE", r(F0 * (1 - b)), -2)]
        if c:
            legs += [(e, "CE", r(F0 * (1 + b + c)), 1), (e, "PE", r(F0 * (1 - b - c)), 1)]
        ent = [P.get((d0, x, k, t)) for x, t, k, q in legs]
        if any(v is None for v in ent):
            continue
        Fx = NF[e]; pnl = 0.0; cost = 0.0
        for (x, t, k, q), v0 in zip(legs, ent):
            v1 = (max(k - Fx, 0) if t == "PE" else max(Fx - k, 0)) if x == e else P.get((e, x, k, t))
            if v1 is None:
                v1 = max(k - Fx, 0) if t == "PE" else max(Fx - k, 0)
            pnl += (v1 - v0) * q; cost += (1.0 + 0.01 * (v0 + v1)) * abs(q) if x != e else (0.5 + 0.01 * v0) * abs(q)
        out.append(dict(d=e, rs=(pnl - cost) / F0 * TODAY * LOT, mv=Fx / F0 - 1))
    return pd.DataFrame(out)


def rep(lab, T):
    end = T.d.max()
    def s(a_, b_):
        x = T.rs[(T.d >= a_) & (T.d < b_)]; yrs = max((pd.Timestamp(b_) - pd.Timestamp(a_)).days / 365.25, 0.1)
        eq = x.cumsum(); return f"Rs {x.sum() / yrs:+,.0f}/yr won {(x > 0).mean() * 100:.0f}% fall {(eq - eq.cummax()).min():+,.0f}"
    t10 = T.tail(3).rs
    print(f"R| {lab:58s} | 2010-22: {s('2010-01-01', '2023-01-01')} | 2023->: {s('2023-01-01', end + pd.Timedelta(days=1))} | "
          f"last 12m: {s(end - pd.Timedelta(days=365), end + pd.Timedelta(days=1))} | worst Rs {T.rs.min():+,.0f} | last 3 mo Rs {t10.sum():+,.0f} ({(t10 > 0).sum()}/3)")


for far, fl in ((1, "next month"),):
    for a in (0.005, 0.01):
        for b in (0.02, 0.03, 0.04, 0.05):
            for c in (0.0, 0.02):
                rep(f"long {fl} {a * 100:.1f}% ITM, short 2x {b * 100:.1f}% OTM{', wings +2%' if c else ''}", run(a, b, c, far))
