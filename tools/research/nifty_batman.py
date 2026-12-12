"""Nifty "Batman" (12 Dec 2026, Amritpal: "Does a batman strategy work, it's formed by ratio spreads in both sides with buying in itm").
Batman = a call ratio spread + a put ratio spread at the same time:
  calls: BUY 1 call a% IN the money (strike F x (1 - a)), SELL 2 calls b% out of the money (F x (1 + b))
  puts : BUY 1 put  a% IN the money (strike F x (1 + a)), SELL 2 puts  b% out of the money (F x (1 - b))
Profit peaks at the two short strikes (the bat's ears); losses are open-ended beyond them. Variants: hold to expiry; stop = close all
at the first close beyond a short strike (where the profit peaks and starts to fall); wings = also BUY 1 call / put c% beyond each
short (caps the open-ended loss: a broken-wing butterfly each side).
Data: NSE bhavcopy Nifty options + futures. MONTHLY (branches optm-*, 2010 -> Oct 2026): enter ~21 days before the monthly expiry
(first session with <= 21 days left). WEEKLY (branches opt-*, Feb 2019 -> Dec 2026): enter the session after the previous expiry.
Prices: close if traded, else settle. Costs: 0.5 pt + 1% of premium a leg per side (x quantity). Rs per set at today's level
(25,900 x 65 lot). Run locally: python nifty_batman.py <optm dir> <opt dir>"""
import glob, os, sys
import numpy as np, pandas as pd
TODAY, LOT = 25900, 65


def load(D, start):
    df = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in sorted(glob.glob(os.path.join(D, "opt_*.csv.gz")))])
    df = df[(df.SYMBOL == "NIFTY") & (df.Date >= start)].copy(); df["PX"] = np.where(df.VOL > 0, df.CLOSE, df.SETTLE)
    o = df[df.INST == "OPT"]; f = df[df.INST == "FUT"].sort_values(["Date", "EXPIRY"])
    P = {(r.Date, r.EXPIRY, r.STRIKE, r.TYPE): r.PX for r in o[["Date", "EXPIRY", "STRIKE", "TYPE", "PX"]].itertuples(index=False)}
    NF = f.groupby("Date").PX.first().to_dict()
    exps = [e for e in sorted(o.EXPIRY.unique()) if e in NF]
    return P, NF, sorted(NF), exps


def cycle(P, NF, days, d0, e, a, b, c, stop):
    F0 = NF[d0]; step = 100 if d0 >= pd.Timestamp("2016-01-01") else 50; r = lambda x: round(x / step) * step  # noqa: E731
    kc_b, kc_s, kp_b, kp_s = r(F0 * (1 - a)), r(F0 * (1 + b)), r(F0 * (1 + a)), r(F0 * (1 - b))
    legs = [("CE", kc_b, 1), ("CE", kc_s, -2), ("PE", kp_b, 1), ("PE", kp_s, -2)]
    if c:
        legs += [("CE", r(F0 * (1 + b + c)), 1), ("PE", r(F0 * (1 - b - c)), 1)]
    ent = {}
    for t, k, q in legs:
        v = P.get((d0, e, k, t))
        if v is None:
            return None
        ent[(t, k)] = v
    cost = sum((0.5 + 0.01 * ent[(t, k)]) * abs(q) for t, k, q in legs)
    xd, xF, final = e, NF[e], True
    if stop:
        for d in [x for x in days if d0 < x < e]:
            if NF[d] >= kc_s or NF[d] <= kp_s:
                xd, xF, final = d, NF[d], False; break
    pnl = 0.0
    for t, k, q in legs:
        v = (max(k - xF, 0) if t == "PE" else max(xF - k, 0)) if final else P.get((xd, e, k, t), max(k - xF, 0) if t == "PE" else max(xF - k, 0))
        pnl += (v - ent[(t, k)]) * q
        if not final:
            cost += (0.5 + 0.01 * v) * abs(q)
    return (pnl - cost) / F0 * TODAY * LOT, -sum(ent[(t, k)] * q for t, k, q in legs) / F0 * TODAY


def run(data, weekly, a, b, c=0.0, stop=False):
    P, NF, days, exps = data; out = []
    for e0, e in zip(exps[:-1], exps[1:]):
        if weekly:
            if (e - e0).days > 8:
                continue
            dd = [d for d in days if e0 < d < e]
        else:
            if e.month == e0.month or (e - e0).days < 20:
                continue                                   # monthly expiries only (last of each month)
            dd = [d for d in days if 0 < (e - d).days <= 21]
        if not dd:
            continue
        r = cycle(P, NF, days, dd[0], e, a, b, c, stop)
        if r:
            out.append(dict(d=e, rs=r[0], net=r[1]))
    return pd.DataFrame(out)


def rep(lab, T):
    if T.empty:
        print(f"R| {lab}: no trades"); return
    end = T.d.max()
    def s(a_, b_):
        x = T.rs[(T.d >= a_) & (T.d < b_)]; yrs = max((pd.Timestamp(b_) - pd.Timestamp(a_)).days / 365.25, 0.1)
        if not len(x):
            return "-"
        eq = x.cumsum(); dd = (eq - eq.cummax()).min()
        return f"Rs {x.sum() / yrs:+,.0f}/yr won {(x > 0).mean() * 100:.0f}% fall {dd:+,.0f}"
    print(f"R| {lab:52s} | net {'credit' if T.net.median() > 0 else 'debit'} {abs(T.net.median()):4.0f} pts | all: {s('2010-01-01', end + pd.Timedelta(days=1))} | "
          f"2023->: {s('2023-01-01', end + pd.Timedelta(days=1))} | last 12m: {s(end - pd.Timedelta(days=365), end + pd.Timedelta(days=1))} | worst Rs {T.rs.min():+,.0f}")


M = load(sys.argv[1], "2010-01-01"); W = load(sys.argv[2], "2019-01-01")
print("R| ===== MONTHLY (2010 -> Oct 2026), enter ~21 days before expiry")
for a in (0.005, 0.01):
    for b in (0.02, 0.03, 0.04):
        for c, stop in ((0.0, False), (0.0, True), (0.02, False)):
            rep(f"buy {a * 100:.1f}% ITM, sell 2x {b * 100:.0f}% OTM{', wings +2%' if c else ''}{', stop at short' if stop else ', hold'}", run(M, False, a, b, c, stop))
print("R| ===== WEEKLY (Feb 2019 -> Dec 2026), enter the day after the previous expiry")
for a in (0.005, 0.01):
    for b in (0.01, 0.015, 0.02):
        for c, stop in ((0.0, False), (0.0, True), (0.01, False)):
            rep(f"buy {a * 100:.1f}% ITM, sell 2x {b * 100:.1f}% OTM{', wings +1%' if c else ''}{', stop at short' if stop else ', hold'}", run(W, True, a, b, c, stop))
