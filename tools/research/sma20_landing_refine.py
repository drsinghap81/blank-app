"""5 Dec 2026 (Amritpal: "come back to 20 sma landing, can we refine it for a swing trade of 4-5 days").
Every LANDING on a rising 20 SMA, liquid NSE stocks (>= Rs 20 cr/day), 2016 ->:
  bar i: 20 SMA rising (above its value 5 bars ago); the low touches the 20 SMA (<= SMA x 1.01); the close holds (>= SMA x 0.99);
  a push before it: the highest high of the last 15 bars >= SMA x 1.04; reversal look: close in the upper half of the bar.
  One landing per stock per 5 bars.
Entries / stops / exits compared (cost 0.4% a round trip):
  E1 buy above bar i's high next day (stop order)   E2 buy at bar i's close
  S1 bar i's low   S2 3% under the 20 SMA   S3 entry - 2 x ATR(14)   S0 no stop
  X5 close of day 5 (X4 day 4)   XT the earlier swing high (the push high) as a target, else day 5
Features (known on bar i): rs63 (stock 3-month return minus Nifty's), nifty regime (Nifty > its 50 DMA), slope (20 SMA change over 10
bars), push (push high / SMA - 1), depth (push high -> bar i low), vol (5-day / 50-day volume), a200, hi52 (close / 252-day high), landing
number (landings in the last 60 bars incl. this one).
Filters chosen on 2016-2022 (TRAIN), checked on 2023 -> (TEST). R| lines."""
import os, sys, time
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402
import ath_confirm_test as AC  # noqa: E402   (5 Dec 2026: the app's Momentum / 9-21 system trades = the shortlist)
COST = 0.004
nif = yf.download("^NSEI", start="2014-01-01", auto_adjust=True, progress=False)["Close"].squeeze(); nif.index = pd.to_datetime(nif.index).tz_localize(None)
n63 = (nif / nif.shift(63) - 1); nreg = nif > nif.rolling(50).mean(); reg200 = (nif > nif.rolling(200).mean()).to_dict()
tick = list(symbols("NSE").ticker)
if os.environ.get("PILOT"):
    tick = sorted(tick)[:300]
EV = []; BASE = []          # 5 Dec 2026: baseline = every 5th day inside a system holding, close -> close 5 days later
for i0 in range(0, len(tick), 150):
    ch = tick[i0:i0 + 150]; d = None
    for _ in range(3):
        try:
            d = yf.download(ch, start="2014-06-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
        except Exception:  # noqa: BLE001
            time.sleep(15)
    if d is None or d.empty:
        continue
    for t in ch:
        try:
            x = pd.DataFrame({"o": d["Open"][t], "h": d["High"][t], "l": d["Low"][t], "c": d["Close"][t], "v": d["Volume"][t]}).dropna()
        except Exception:  # noqa: BLE001
            continue
        x = x[(x.c > 0) & (x.o > 0)]
        if len(x) < 300:
            continue
        x.index = pd.to_datetime(x.index).tz_localize(None)
        o, h, l, c, v = (x[k].values.astype(float) for k in "ohlcv"); n = len(c)
        s20 = x.c.rolling(20).mean().values; s200 = x.c.rolling(200).mean().values; val = (x.c * x.v).rolling(20).mean().values
        tr = np.maximum(h - l, np.maximum(abs(h - np.roll(c, 1)), abs(l - np.roll(c, 1)))); atr = pd.Series(tr).rolling(14).mean().values
        hh15 = x.h.rolling(15).max().values; h252 = x.h.rolling(252).max().values
        v5 = x.v.rolling(5).mean().values; v50 = x.v.rolling(50).mean().values
        N63 = n63.reindex(x.index).ffill().values; NR = nreg.reindex(x.index).ffill().values
        wk = x.c.resample("W-FRI").last().dropna(); s30 = wk.rolling(30).mean(); wk_ok = ((wk > s30) & (s30 > s30.shift(4))).values
        wk_idx = np.searchsorted(wk.index.values, x.index.values, side="left") - 1
        insys = np.zeros(n, bool); sysk = np.array([""] * n, dtype=object)
        try:
            X2 = x.rename(columns={"o": "O", "h": "H", "l": "L", "c": "C", "v": "V"})
            for tt in AC.trades_for(t.replace(".NS", ""), X2, reg200):
                if (tt["sys"] == "tf" and tt["v"] == "B") or (tt["sys"] == "mom" and tt["v"] == "C"):     # the live route's entries
                    a = x.index.searchsorted(tt["d"]); b = x.index.searchsorted(tt["dx"])
                    insys[a:b] = True; sysk[a:b] = tt["sys"]
        except Exception:  # noqa: BLE001
            pass
        for i in range(260, n - 6, 5):
            if insys[i] and val[i] >= 2e8:
                BASE.append(dict(d=x.index[i], sysk=sysk[i], r=c[i + 5] / c[i] - 1 - COST, a20=c[i] > s20[i] * 1.04))
        lastev = -99; evs = []
        for i in range(260, n - 7):
            if val[i] < 2e8 or not s20[i] > s20[i - 5] or i - lastev < 5:
                continue
            if not (l[i] <= s20[i] * 1.01 and c[i] >= s20[i] * 0.99 and hh15[i - 1] >= s20[i] * 1.04):
                continue
            rng = h[i] - l[i]
            if rng <= 0 or c[i] < l[i] + 0.5 * rng:
                continue
            lastev = i; evs.append(i)
            land_n = sum(1 for e in evs if e >= i - 60)
            r = dict(d=x.index[i], sym=t, rs63=(c[i] / c[i - 63] - 1) - (N63[i] if not np.isnan(N63[i]) else 0), reg=bool(NR[i]) if NR[i] == NR[i] else True,
                     slope=s20[i] / s20[i - 10] - 1, push=hh15[i - 1] / s20[i] - 1, depth=1 - l[i] / hh15[i - 1], vol=v5[i] / v50[i] if v50[i] else 1,
                     a200=c[i] > s200[i], hi52=c[i] / h252[i], land=land_n, st2=bool(wk_ok[wk_idx[i]]) if wk_idx[i] >= 30 else False,
                     insys=bool(insys[i]), sysk=sysk[i])
            tgt = hh15[i - 1]
            for E in ("E1", "E2"):
                if E == "E1":
                    j = i + 1; ent = h[i] * 1.001
                    if h[j] < ent:
                        for S in ("S0", "S1", "S2", "S3"):
                            for X in ("X4", "X5", "XT"):
                                r[f"{E}{S}{X}"] = np.nan
                        continue
                    ent = max(ent, o[j]); j0 = j
                else:
                    ent = c[i]; j0 = i + 1
                stops = dict(S0=-1.0, S1=l[i], S2=s20[i] * 0.97, S3=ent - 2 * atr[i])
                for S, stp in stops.items():
                    for X in ("X4", "X5", "XT"):
                        last = (i + 1 if E == "E1" else i) + (4 if X == "X4" else 5); last = min(last, n - 1); out = None
                        for k in range(j0, last + 1):
                            if stp > 0 and l[k] <= stp:
                                out = min(o[k], stp) if k > j0 or E == "E2" else stp; break
                            if X == "XT" and h[k] >= tgt and tgt > ent:
                                out = max(o[k], tgt) if k > j0 else tgt; break
                        if out is None:
                            out = c[last]
                        r[f"{E}{S}{X}"] = out / ent - 1 - COST
            EV.append(r)
    print(f"R| loaded {i0 + len(ch)} / {len(tick)}: {len(EV)} landings", flush=True)
D = pd.DataFrame(EV); D = D[D.d >= "2016-01-01"]
TR = D[D.d < "2023-01-01"]; TE = D[D.d >= "2023-01-01"]
cols = [k for k in D.columns if k.startswith("E")]
print(f"R| ===== {len(D)} landings ({len(TR)} train 2016-22, {len(TE)} test 2023-26). Avg % a trade after costs, win rate:", flush=True)
for k in cols:
    a, b = TR[k].dropna(), TE[k].dropna()
    print(f"R|   {k}: train {a.mean() * 100:+.2f}% won {(a > 0).mean() * 100:.0f}% ({len(a)}) | test {b.mean() * 100:+.2f}% won {(b > 0).mean() * 100:.0f}% ({len(b)})", flush=True)
print("R| ===== SHORTLISTS (avg % a trade after costs, won, trades/yr): all landings | Stage 2 (weekly close > rising 30-wk SMA) | held by Momentum / 9-21", flush=True)
for k in ("E2S0X5", "E2S0X4", "E1S0X5", "E1S1X5", "E2S3X5", "E1S3X5", "E2S0XT"):
    out = []
    for nm, m in (("all", np.ones(len(D), bool)), ("stage2", D.st2.values), ("in system", D.insys.values), ("in Momentum", (D.sysk == "mom").values),
                  ("in 9/21", (D.sysk == "tf").values)):
        Z = D[m]; a = Z[Z.d < "2023-01-01"][k].dropna(); b = Z[Z.d >= "2023-01-01"][k].dropna(); rec = Z[Z.d >= Z.d.max() - pd.Timedelta(days=365)][k].dropna()
        out.append(f"{nm}: train {a.mean() * 100:+.2f}% / test {b.mean() * 100:+.2f}% won {(b > 0).mean() * 100:.0f}% ({len(a) / 7 + 0:.0f}+{len(b) / 3.9:.0f}/yr) last12m {rec.mean() * 100:+.2f}%")
    print(f"R|   {k}: " + " | ".join(out), flush=True)
Bz = pd.DataFrame(BASE); Bz = Bz[Bz.d >= "2016-01-01"]
for nm, m in (("any day in system", np.ones(len(Bz), bool)), ("in Momentum", (Bz.sysk == "mom").values), ("in 9/21", (Bz.sysk == "tf").values),
              ("in system, price > 4% above the 20 SMA (extended)", Bz.a20.values)):
    W = Bz[m]; a = W[W.d < "2023-01-01"].r; b = W[W.d >= "2023-01-01"].r; rec = W[W.d >= W.d.max() - pd.Timedelta(days=365)].r
    print(f"R|   BASELINE 5-day hold, {nm}: train {a.mean() * 100:+.2f}% / test {b.mean() * 100:+.2f}% won {(b > 0).mean() * 100:.0f}% | last12m {rec.mean() * 100:+.2f}% ({len(W)})", flush=True)
Z = D[D.insys]
for k in ("E2S0X5", "E1S1X5", "E2S3X5"):
    by = Z.groupby(Z.d.dt.year)[k].agg(["mean", "count"])
    print(f"R|   in system {k} by year: " + ", ".join(f"{y} {r['mean'] * 100:+.2f}% ({int(r['count'])})" for y, r in sorted(by.iterrows(), reverse=True)), flush=True)
for f in ("land", "depth", "vol", "rs63", "reg"):
    if f == "reg":
        print(f"R|   in system E2S0X5 nifty > 50 DMA {Z[Z.reg].E2S0X5.mean() * 100:+.2f}% ({Z.reg.sum()}) vs below {Z[~Z.reg].E2S0X5.mean() * 100:+.2f}% ({(~Z.reg).sum()})", flush=True)
        continue
    qs = Z[f].quantile([.33, .67]).values
    parts = []
    for lo, hi, nm in ((-np.inf, qs[0], "low"), (qs[0], qs[1], "mid"), (qs[1], np.inf, "high")):
        W = Z[(Z[f] > lo) & (Z[f] <= hi)]
        parts.append(f"{nm} {W.E2S0X5.mean() * 100:+.2f}% / {W.E1S1X5.mean() * 100:+.2f}% ({len(W)})")
    print(f"R|   in system by {f} (cuts {np.round(qs, 3).tolist()}): E2S0X5 / E1S1X5 " + " | ".join(parts), flush=True)
best = max(cols, key=lambda k: TR[k].mean())
print(f"R| ===== feature buckets (quintiles on train) for {best} and E2S0X5 (pure 5-day hold from the landing close):", flush=True)
for f in ("rs63", "slope", "push", "depth", "vol", "hi52", "land"):
    qs = TR[f].quantile([.2, .4, .6, .8]).values
    for key in (best, "E2S0X5"):
        rowtr = []; rowte = []
        for q in range(5):
            lo = -np.inf if q == 0 else qs[q - 1]; hi = np.inf if q == 4 else qs[q]
            a = TR[(TR[f] > lo) & (TR[f] <= hi)][key].dropna(); b = TE[(TE[f] > lo) & (TE[f] <= hi)][key].dropna()
            rowtr.append(f"{a.mean() * 100:+.2f}"); rowte.append(f"{b.mean() * 100:+.2f}")
        print(f"R|   {f:5s} {key:7s} cuts {np.round(qs, 3).tolist()} | train by quintile {rowtr} | test {rowte}", flush=True)
for f in ("reg", "a200"):
    for key in (best, "E2S0X5"):
        print(f"R|   {f:5s} {key:7s} | train True {TR[TR[f]][key].mean() * 100:+.2f}% False {TR[~TR[f]][key].mean() * 100:+.2f}% | "
              f"test True {TE[TE[f]][key].mean() * 100:+.2f}% False {TE[~TE[f]][key].mean() * 100:+.2f}%", flush=True)
D.to_pickle("/tmp/landings.pkl")
# simple greedy filter search on TRAIN (top-2 quintile style thresholds), then report on TEST
cand = []
for f in ("rs63", "slope", "push", "depth", "vol", "hi52", "land"):
    for qq in (0.2, 0.4, 0.6, 0.8):
        thr = TR[f].quantile(qq)
        cand.append((f, ">", thr)); cand.append((f, "<=", thr))
cand += [("reg", "==", True), ("a200", "==", True)]
def apply(Z, flt):
    m = np.ones(len(Z), bool)
    for f, op, thr in flt:
        m &= (Z[f] > thr).values if op == ">" else (Z[f] <= thr).values if op == "<=" else (Z[f] == thr).values
    return Z[m]
for key in (best, "E2S0X5", "E1S2X5", "E2S2X5"):
    flt = []
    for step in range(3):
        bestc = None; bestv = -9
        for cnd in cand:
            if any(cnd[0] == f[0] for f in flt):
                continue
            Z = apply(TR, flt + [cnd])[key].dropna()
            if len(Z) < 1500:
                continue
            if Z.mean() > bestv:
                bestv, bestc = Z.mean(), cnd
        if bestc is None:
            break
        flt.append(bestc)
        a = apply(TR, flt)[key].dropna(); b = apply(TE, flt)[key].dropna(); yrs = apply(D, flt)
        by = yrs.groupby(yrs.d.dt.year)[key].mean() * 100
        print(f"R| {key} filters {[(f, o, round(float(t), 3) if not isinstance(t, (bool, np.bool_)) else t) for f, o, t in flt]} | train {a.mean() * 100:+.2f}% won {(a > 0).mean() * 100:.0f}% "
              f"({len(a)}, {len(a) / 7:.0f}/yr) | TEST {b.mean() * 100:+.2f}% won {(b > 0).mean() * 100:.0f}% ({len(b)}, {len(b) / 3.9:.0f}/yr) | by year "
              + ", ".join(f"{y} {v:+.2f}" for y, v in sorted(by.items(), reverse=True)), flush=True)
