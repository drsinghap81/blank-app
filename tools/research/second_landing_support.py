"""5 Dec 2026 (Amritpal: "If first landing shows a bit of support then we can try second landing entry").
Band landings as tools/research/sma20_band_first_landing.py. Only the 2nd landing is bought, and only when the 1st landing "showed support":
  held : no close below the band bottom between the 1st and 2nd landing (the count already needs that) - the plain 2nd landing
  HH   : the bounce after the 1st landing made a higher high (above the highest high of the 20 bars before the 1st landing)
  HL   : the 2nd landing's low stays above the 1st landing's low (higher low)
  bounce >= 5% : the high after the 1st landing is at least 5% above the 1st landing's close
Entries: buy the 2nd landing close (5d / 10d / trail = first close below the band bottom, max 40) and a structure stop version:
  buy the close, stop 1% under the 1st landing's low (intraday), same exits.
Groups: all liquid | Stage 2 | any systems' shortlist (Momentum / Cup 9/21 near trigger, after weekly / daily cup close) | strong industry.
Baselines: any day in the group, and the 1st landing in the group. Liquid NSE (Rs 20 cr+/day), 2016 ->, cost 0.4%."""
import os, sys, time
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402
COST = 0.004
IND = pd.read_csv(os.path.join(HERE, "..", "..", "data", "universe", "nse_industry.csv")).set_index("symbol")["industry"].to_dict()
tick = list(symbols("NSE").ticker)
if os.environ.get("PILOT"):
    tick = sorted(tick)[:300]
EV, BASE, RET = [], [], {}


def watch_masks(x):
    n = len(x); idx = x.index; c = x.C.values
    # monthly ATH trigger (completed months only)
    mc = x.C.resample("ME").last(); mh = x.H.resample("ME").max()
    run = mc.cummax(); athm = np.zeros(len(mc), int); best = -1
    for m in range(len(mc)):
        if best < 0 or mc.iloc[m] >= mc.iloc[best]:
            best = m
        athm[m] = best
    mpos = np.searchsorted(mc.index.values, idx.values, side="left") - 1      # last COMPLETED month before the day
    mom = np.zeros(n, bool); tf = np.zeros(n, bool)
    for i in range(n):
        m = mpos[i]
        if m < 12:
            continue
        a = athm[m]; age = m - a; trig = mh.iloc[a]
        if trig * 0.85 <= c[i] < trig:
            if age >= 24:
                mom[i] = True
            elif 12 <= age <= 23:
                tf[i] = True
    # weekly cup close
    wc = x.C.resample("W-FRI").last().dropna(); wv = wc.values; wcup = np.zeros(n, bool)
    pm = -1
    for w in range(1, len(wv)):
        if pm < 0 or wv[w - 1] >= wv[pm]:
            pm = w - 1
        if wv[w] > wv[pm] and w - pm >= 26 and wv[pm:w].min() <= 0.8 * wv[pm]:
            a = idx.searchsorted(wc.index[w], side="right"); wcup[a:a + 20] = True
    # daily cup close
    dcup = np.zeros(n, bool); pm = -1
    for i in range(1, n):
        if pm < 0 or c[i - 1] >= c[pm]:
            pm = i - 1
        if c[i] > c[pm] and i - pm >= 20 and c[pm:i].min() <= 0.85 * c[pm]:
            dcup[i + 1:i + 11] = True
    return mom, tf, wcup, dcup


for i0 in range(0, len(tick), 150):
    ch = tick[i0:i0 + 150]; d = None
    for _ in range(3):
        try:
            d = yf.download(ch, start="2005-01-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
        except Exception:  # noqa: BLE001
            time.sleep(15)
    if d is None or d.empty:
        continue
    for t in ch:
        try:
            x = pd.DataFrame({"O": d["Open"][t], "H": d["High"][t], "L": d["Low"][t], "C": d["Close"][t], "V": d["Volume"][t]}).dropna()
        except Exception:  # noqa: BLE001
            continue
        x = x[(x.C > 0) & (x.O > 0)]
        if len(x) < 400:
            continue
        x.index = pd.to_datetime(x.index).tz_localize(None); n = len(x)
        o, h, l, c, v = (x[k].values.astype(float) for k in "OHLCV")
        r1 = c[1:] / c[:-1]
        if ((r1 < 0.45) | (r1 > 1.6)).any():
            continue
        sym = t.replace(".NS", ""); val = (x.C * x.V).rolling(20).mean().values
        liq = pd.Series(val >= 2e8, index=x.index)
        RET[sym] = (x.C.pct_change(63).where(liq), IND.get(sym))
        mom, tf, wcup, dcup = watch_masks(x)
        wk = x.C.resample("W-FRI").last().dropna(); s30 = wk.rolling(30).mean(); wk_ok = ((wk > s30) & (s30 > s30.shift(4))).values
        wk_idx = np.searchsorted(wk.index.values, x.index.values, side="left") - 1
        st2 = np.array([bool(wk_ok[w]) if w >= 30 else False for w in wk_idx])
        top = x.H.rolling(20).mean().values; bot = x.L.rolling(20).mean().values; sm = x.C.rolling(20).mean().values
        start = max(260, x.index.searchsorted(pd.Timestamp("2015-12-01")))
        tag = lambda i: dict(sym=sym, d=x.index[i], mom=mom[i], tf=tf[i], wcup=wcup[i], dcup=dcup[i], st2=st2[i])  # noqa: E731
        for i in range(start, n - 11, 5):
            if val[i] >= 2e8:
                BASE.append(dict(tag(i), r5=c[i + 5] / c[i] - 1 - COST, r10=c[i + 10] / c[i] - 1 - COST))
        armed = False; above = False; k = 0; L1 = None
        hh20 = x.H.rolling(20).max().values
        for i in range(30, n - 41):
            if c[i] < bot[i]:
                armed = False; above = False; k = 0; L1 = None; continue
            if not armed:
                if c[i] > top[i] and sm[i] > sm[i - 5]:
                    armed = True; above = True; k = 0
                continue
            if c[i] > top[i]:
                above = True
            rng = h[i] - l[i]
            if not (above and l[i] <= top[i] and c[i] >= bot[i] and rng > 0 and c[i] >= l[i] + 0.5 * rng and sm[i] > sm[i - 5]):
                continue
            k += 1; above = False
            if k == 1:
                L1 = dict(i=i, low=l[i], close=c[i], prevhh=hh20[i - 1])
            if i < start or val[i] < 2e8 or k > 2:
                continue
            sup = {}
            if k == 2 and L1:
                mx = h[L1["i"] + 1:i].max() if i > L1["i"] + 1 else h[i]
                sup = dict(HH=mx > L1["prevhh"], HL=l[i] > L1["low"], B5=mx >= L1["close"] * 1.05, gap=i - L1["i"], l1low=L1["low"])
            tr = None
            for j in range(i + 1, i + 41):
                if c[j] < bot[j]:
                    tr = c[j] / c[i] - 1 - COST; break
            row = dict(tag(i), n=k, L5=c[i + 5] / c[i] - 1 - COST, L10=c[i + 10] / c[i] - 1 - COST,
                       LT=tr if tr is not None else c[i + 40] / c[i] - 1 - COST, **{k2: v2 for k2, v2 in sup.items() if k2 != "l1low"})
            if k == 2 and sup:
                stp = sup["l1low"] * 0.99; ent = c[i]; row["risk"] = ent / stp - 1

                def run(maxd, trail):
                    for q in range(i + 1, min(n, i + maxd + 1)):
                        if l[q] <= stp:
                            return min(o[q], stp) / ent - 1 - COST
                        if trail and c[q] < bot[q]:
                            return c[q] / ent - 1 - COST
                    return c[min(n - 1, i + maxd)] / ent - 1 - COST
                row.update(S10=run(10, False), ST=run(40, True)) if ent > stp else None
            EV.append(row)
    print(f"R| loaded {i0 + len(ch)} / {len(tick)}: {len(EV)} landings, {len(BASE)} baseline days", flush=True)

# industry strength (top 20% by 63-day equal-weight return, >= 3 liquid members)
R = pd.DataFrame({s: v[0] for s, v in RET.items()}); ind = pd.Series({s: v[1] for s, v in RET.items()})
IR = {}
for g, mem in ind.dropna().groupby(ind.dropna()).groups.items():
    sub = R[list(mem)]
    IR[g] = sub.mean(axis=1).where(sub.notna().sum(axis=1) >= 3)
IR = pd.DataFrame(IR); RK = IR.rank(axis=1, pct=True)


def strong(df):
    out = []
    for s, dd in zip(df.sym, df.d):
        g = ind.get(s)
        try:
            out.append(bool(g is not None and RK.at[dd, g] >= 0.8))
        except Exception:  # noqa: BLE001
            out.append(False)
    return np.array(out, bool)


D = pd.DataFrame(EV); D = D[D.d >= "2016-01-01"]; B = pd.DataFrame(BASE); B = B[B.d >= "2016-01-01"]
D["strong"] = strong(D); B["strong"] = strong(B); end = D.d.max()
for Z in (D, B):
    Z["any"] = Z.mom | Z.tf | Z.wcup | Z.dcup


def stat(s, d):
    s = s.dropna(); d = d[s.index]
    if not len(s):
        return "n/a"
    a = s[d < "2023-01-01"]; b = s[d >= "2023-01-01"]; r = s[d >= end - pd.Timedelta(days=365)]
    return f"{a.mean() * 100:+.2f} / {b.mean() * 100:+.2f}% ({(b > 0).mean() * 100:.0f}% won) 12m {r.mean() * 100:+.2f}%"


SL = (("All liquid", lambda Z: np.ones(len(Z), bool)), ("Stage 2", lambda Z: Z.st2.values.astype(bool)), ("Any shortlist", lambda Z: Z["any"].values),
      ("Any shortlist + strong industry", lambda Z: (Z["any"] & Z.strong).values), ("After daily cup close", lambda Z: Z.dcup.values),
      ("After weekly cup close", lambda Z: Z.wcup.values), ("Momentum near trigger", lambda Z: Z.mom.values))
print("R| ===== avg % a trade after costs, buy the close: train 2016-22 / test 2023-26 (test win rate), last 12 months", flush=True)
for nm, f in SL:
    Bz = B[f(B)]; Z1 = D[(D.n == 1).values & f(D)]; Z2 = D[(D.n == 2).values & f(D)]
    print(f"R| {nm}: BASELINE any day 10d {stat(Bz.r10, Bz.d)}", flush=True)
    print(f"R| {nm}: 1st landing ({len(Z1) / 10.9:.0f}/yr) 10d {stat(Z1.L10, Z1.d)} | trail {stat(Z1.LT, Z1.d)}", flush=True)
    for lab, m in (("2nd landing, 1st held (plain)", np.ones(len(Z2), bool)), ("2nd + higher high", Z2.HH.values.astype(bool)),
                   ("2nd + higher low", Z2.HL.values.astype(bool)), ("2nd + HH + HL", (Z2.HH & Z2.HL).values.astype(bool)),
                   ("2nd + bounce >= 5%", Z2.B5.values.astype(bool)), ("2nd + HL + bounce >= 5%", (Z2.HL & Z2.B5).values.astype(bool))):
        Z = Z2[m]
        print(f"R| {nm}: {lab} ({len(Z) / 10.9:.0f}/yr) 5d {stat(Z.L5, Z.d)} | 10d {stat(Z.L10, Z.d)} | trail {stat(Z.LT, Z.d)}"
              f" || stop under 1st-landing low (median risk {Z.risk.median() * 100:.1f}%): 10d {stat(Z.S10, Z.d)} | trail {stat(Z.ST, Z.d)}", flush=True)
for nm, f in SL[:3]:
    Z = D[(D.n == 2).values & f(D)]; Z = Z[(Z.HH & Z.HL).values.astype(bool)]
    by = Z.groupby(Z.d.dt.year).L10.agg(["mean", "count"])
    print(f"R| {nm}, 2nd + HH + HL, 10d by year: " + ", ".join(f"{y} {r['mean'] * 100:+.1f}% ({int(r['count'])})" for y, r in sorted(by.iterrows(), reverse=True)), flush=True)
