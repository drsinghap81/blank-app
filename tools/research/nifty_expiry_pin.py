"""Where does Nifty settle on weekly expiry, and which earlier number of that week is it closest to? (12 Dec 2026, Amritpal:
"Can you check nifty expires at what number each week and that number is closest to which number if we consider other days of week")
Data: Nifty 50 index OHLC (branches idx-*), Nifty weekly expiries + option OI (branches opt-*, nearest 3 expiries), Feb 2019 -> Oct 2026.
For each weekly expiry: the expiry-day close vs every earlier number of the same week (the sessions after the previous expiry):
  each session's OPEN / CLOSE by days before expiry (D-1 = the day before ...), the week's first open, the previous expiry close,
  the week's high / low / midpoint so far (up to D-1), the max-pain strike and the biggest-OI call / put strikes at D-1's close,
  and the nearest 100 / 500 round number at D-1. Reports median distance (points and %), how often within 0.25% / 0.5%, and how
  often each is the closest. A random-walk check: the same stats with each week's closes shuffled is not needed - nearer days are
  naturally closer; the table shows how much closer.
Run locally: python nifty_expiry_pin.py <idx dir> <opt dir>"""
import glob, os, sys
import numpy as np, pandas as pd

I = pd.concat([pd.read_csv(f, parse_dates=["Date"]) for f in sorted(glob.glob(os.path.join(sys.argv[1], "idx_*.csv.gz")))])
I = I[I.INDEX == "Nifty 50"].drop_duplicates("Date").set_index("Date").sort_index()
O = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in sorted(glob.glob(os.path.join(sys.argv[2], "opt_*.csv.gz")))])
O = O[(O.SYMBOL == "NIFTY") & (O.INST == "OPT") & (O.Date >= "2019-02-01")]
exps = sorted(e for e in O.EXPIRY.unique() if e in I.index)
rows = []
for e0, e in zip(exps[:-1], exps[1:]):
    if (e - e0).days > 8:
        continue
    wk = I[(I.index > e0) & (I.index <= e)]
    if len(wk) < 2 or wk.index[-1] != e:
        continue
    C = wk.CLOSE.iloc[-1]; pre = wk.iloc[:-1]; n = len(pre); d1 = pre.index[-1]
    cand = {"prev expiry close": I.CLOSE.loc[e0], "week's first open": wk.OPEN.iloc[0], "expiry-day open": wk.OPEN.iloc[-1]}
    for k in range(1, min(n, 4) + 1):
        cand[f"close D-{k}"] = pre.CLOSE.iloc[-k]
    hi, lo = pre.HIGH.max(), pre.LOW.min()
    cand.update({"week high so far": hi, "week low so far": lo, "week mid so far": (hi + lo) / 2,
                 "nearest 100 at D-1": round(pre.CLOSE.iloc[-1] / 100) * 100, "nearest 500 at D-1": round(pre.CLOSE.iloc[-1] / 500) * 500})
    oi = O[(O.Date == d1) & (O.EXPIRY == e)]
    if len(oi) > 10:
        ce = oi[oi.TYPE == "CE"].set_index("STRIKE").OI; pe = oi[oi.TYPE == "PE"].set_index("STRIKE").OI
        ks = sorted(set(ce.index) | set(pe.index))
        pain = {s: sum(max(s - k, 0) * ce.get(k, 0) for k in ks) + sum(max(k - s, 0) * pe.get(k, 0) for k in ks) for s in ks}
        cand["max pain at D-1"] = min(pain, key=pain.get)
        if len(ce):
            cand["biggest call OI at D-1"] = ce.idxmax()
        if len(pe):
            cand["biggest put OI at D-1"] = pe.idxmax()
    for k_, v in cand.items():
        rows.append(dict(e=e, wd=e.day_name()[:3], cand=k_, dist=abs(C - v), pct=abs(C / v - 1) * 100))
R = pd.DataFrame(rows)
best = R.loc[R.groupby("e").pct.idxmin()].cand.value_counts(normalize=True).mul(100)
n_e = R.e.nunique()
print(f"R| {n_e} weekly expiries {R.e.min().date()} -> {R.e.max().date()} (Thursday until Aug 2025, Tuesday since)")
G = R.groupby("cand").agg(n=("pct", "size"), med_pts=("dist", "median"), med_pct=("pct", "median"),
                          w25=("pct", lambda x: (x <= 0.25).mean() * 100), w50=("pct", lambda x: (x <= 0.5).mean() * 100)).sort_values("med_pct")
for c, g in G.iterrows():
    print(f"R| {c:24s} | median gap {g.med_pts:6.0f} pts ({g.med_pct:.2f}%) | within 0.25%: {g.w25:3.0f}% of weeks | within 0.5%: {g.w50:3.0f}% | closest of all: {best.get(c, 0):4.1f}% of weeks")
for lab, m in (("2025-26 only", R.e >= "2025-01-01"), ("2019-22", R.e < "2023-01-01")):
    S = R[m].groupby("cand").pct.median().sort_values().head(6)
    print(f"R| {lab}: median gap " + ", ".join(f"{k} {v:.2f}%" for k, v in S.items()))
