"""Is the Nifty weekly expiry close near the VWAP of some day of that week? (12 Dec 2026, Amritpal, after nifty_expiry_pin.py:
"Is it near vwap of some day").
The Nifty index has no volume, so each bar's index typical price ((H+L+C)/3) is weighted by NIFTYBEES (the Nifty ETF) volume in the
same bar. Bars: 60-minute, Nov 2023 -> Nov 2026 (Yahoo, hourly-data branch); 5-minute Aug -> Nov 2026 as a check.
Expiries: Nifty weekly expiries from the opt-* branches. For each expiry, the expiry close vs: VWAP of each earlier day of that week
(D-1, D-2, D-3, D-4), the week's anchored VWAP up to D-1 (from the session after the previous expiry), VWAP anchored at the previous
expiry, and the expiry day's own VWAP (includes the close itself - shown only for reference). Baseline: the D-1 close.
Run locally: python nifty_expiry_vwap.py <hourly dir> <opt dir>"""
import glob, os, sys
import numpy as np, pandas as pd

H, OD = sys.argv[1], sys.argv[2]
exps = set()
for f in sorted(glob.glob(os.path.join(OD, "opt_*.csv.gz")))[-3:]:
    x = pd.read_csv(f, usecols=["SYMBOL", "INST", "EXPIRY"], parse_dates=["EXPIRY"]); exps |= set(x[(x.SYMBOL == "NIFTY") & (x.INST == "OPT")].EXPIRY)
exps = sorted(exps)


def bars(tf):
    a = pd.read_csv(os.path.join(H, f"nifty_{tf}.csv"), parse_dates=["Datetime"]); b = pd.read_csv(os.path.join(H, f"niftybees_{tf}.csv"), parse_dates=["Datetime"])
    m = a.merge(b[["Datetime", "Volume"]].rename(columns={"Volume": "V"}), on="Datetime")
    m["t"] = m.Datetime.dt.tz_localize(None) if m.Datetime.dt.tz is not None else m.Datetime
    m["d"] = m.t.dt.normalize(); m["tp"] = (m.High + m.Low + m.Close) / 3; m = m[m.V > 0]
    return m


for tf in ("60m", "5m"):
    m = bars(tf); days = sorted(m.d.unique())
    dv = m.groupby("d").apply(lambda g: (g.tp * g.V).sum() / g.V.sum()); dc = m.groupby("d").Close.last()
    rows = []
    E = [e for e in exps if e in dv.index]
    for e in E:
        k = days.index(e); prev = [x for x in exps if x < e]
        if not prev or k < 1:
            continue
        e0 = prev[-1]; wk = [d for d in days if e0 < d < e]
        if not wk:
            continue
        C = dc[e]; cand = {"close D-1 (baseline)": dc[wk[-1]]}
        for j in range(1, min(len(wk), 4) + 1):
            cand[f"VWAP D-{j}"] = dv[wk[-j]]
        g = m[m.d.isin(wk)]; cand["week VWAP to D-1"] = (g.tp * g.V).sum() / g.V.sum()
        if e0 in dv.index:
            g2 = m[(m.d >= e0) & (m.d < e)]; cand["VWAP from prev expiry"] = (g2.tp * g2.V).sum() / g2.V.sum()
        cand["expiry-day own VWAP (ref)"] = dv[e]
        for c_, v in cand.items():
            rows.append(dict(e=e, cand=c_, pct=abs(C / v - 1) * 100, pts=abs(C - v)))
    R = pd.DataFrame(rows)
    if R.empty:
        print(f"R| {tf}: no expiries"); continue
    nb = R[R.cand != "expiry-day own VWAP (ref)"]; best = nb.loc[nb.groupby("e").pct.idxmin()].cand.value_counts(normalize=True).mul(100)
    print(f"R| {tf} bars: {R.e.nunique()} weekly expiries {R.e.min().date()} -> {R.e.max().date()}")
    G = R.groupby("cand").agg(med_pts=("pts", "median"), med=("pct", "median"), w25=("pct", lambda x: (x <= 0.25).mean() * 100),
                              w50=("pct", lambda x: (x <= 0.5).mean() * 100)).sort_values("med")
    for c_, g in G.iterrows():
        print(f"R|   {c_:28s} median gap {g.med_pts:5.0f} pts ({g.med:.2f}%) | within 0.25% {g.w25:3.0f}% | within 0.5% {g.w50:3.0f}% | closest {best.get(c_, 0):4.1f}%")
