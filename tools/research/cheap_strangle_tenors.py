"""Short Nifty strangle at Rs 1 / 2 / 3 / 5 / 10 a leg - weekly, monthly, quarterly (14 Dec 2026, Amritpal: "Do a backtest on nifty
1 rs, 2rs, 3rs so on strangle that I can play safely weekly, monthly, quarterly etc" -> "Short").

Data: NSE F&O bhavcopy Nifty options + futures, end of day. Branches optw-* (every expiry up to 45 days out, strikes +-25%, 2012 ->)
and optl-* (expiries 50-200 days out, strikes +-25%, 2010 ->), merged. Price = close if the contract traded that day, else settle.
Rules
  WEEKLY     at the close of each weekly expiry day, sell the NEXT weekly expiry's CE and PE trading closest to the target premium
             (Nifty weeklies exist from Feb 2019; later Nifty expiry days are used as they are)
  MONTHLY    at the close of each monthly expiry day (last expiry of a month), sell the next monthly expiry's CE and PE
  QUARTERLY  at the close of each quarterly expiry day (Mar / Jun / Sep / Dec monthly), sell the next quarterly expiry's CE and PE
  strike     the CE / PE whose price is closest to the target; a leg priced more than 2x the target is "not available" (skipped)
  exit       hold to expiry, settled at intrinsic on the near future's expiry close; or a stop that buys a leg back at the first daily
             close >= 3x / 5x its premium (the other leg runs)
  filter     NOVIX = every cycle; IV<20 = only when the ATM straddle's implied vol (proxy for India VIX) < 20 at entry
Costs: slippage max(0.15 pt, 1%) a leg per side, Rs 20 brokerage an order, STT 0.1% of the sold premium, 0.05% exchange + GST.
Rs per lot of 65 (today's lot). Margin for one naked lot ~ Rs 1.5 L (SPAN + exposure), so Rs/yr / 1.5 L = return on margin.
Run: python cheap_strangle_tenors.py <dir with optw/*.csv.gz and optl/*.csv.gz>"""
import glob, math, os, sys

import numpy as np
import pandas as pd

D = sys.argv[1] if len(sys.argv) > 1 else "."
fs = sorted(glob.glob(os.path.join(D, "optw", "*.csv.gz"))) + sorted(glob.glob(os.path.join(D, "optl", "*.csv.gz")))
df = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in fs]).drop_duplicates(["Date", "INST", "EXPIRY", "STRIKE", "TYPE"])
df = df[df.SYMBOL == "NIFTY"]
df["PX"] = np.where(df.VOL > 0, df.CLOSE, df.SETTLE)
fut = df[df.INST == "FUT"]; opt = df[(df.INST == "OPT") & (df.PX > 0)]
FUT = {}
for r in fut.itertuples(index=False):
    FUT.setdefault(r.Date, []).append((r.EXPIRY, r.PX))
OPT = {}                                                 # (date, expiry, type) -> DataFrame strike/px
for (d, e, t), g in opt.groupby(["Date", "EXPIRY", "TYPE"]):
    OPT[(d, e, t)] = dict(zip(g.STRIKE.values, g.PX.values))
days = sorted(opt.Date.unique())
EXP = sorted(opt.EXPIRY.unique())
LOT = 65


def f_near(d, e=None):
    L = sorted(FUT.get(d) or [])
    if not L:
        return None
    if e is not None:
        for ex, px in L:
            if ex == e:
                return px
    return L[0][1]


def spot_at_expiry(e):
    """settlement ~ the expiring future's close on its expiry day (or the near future that day)"""
    if e in FUT:
        return f_near(e, e)
    return None


def iv_proxy(d, e, F):
    T = max((e - d).days, 1) / 365
    C, P = OPT.get((d, e, "CE")) or {}, OPT.get((d, e, "PE")) or {}
    ks = sorted(set(C) & set(P), key=lambda k: abs(k - F))
    if not ks:
        return None
    k = ks[0]; st = C[k] + P[k]
    return st / F / math.sqrt(T) * 1.2533 * 100          # straddle ~ 0.8 x sigma x F x sqrt(T)


def slip(p):
    return max(0.15, 0.01 * p)


def cycles(kind):
    """(entry day, expiry) pairs"""
    ex = [e for e in EXP if e in set(days)]
    if kind == "weekly":
        ex = [e for e in ex if e >= pd.Timestamp("2019-02-01")]
    else:
        m = pd.Series(ex); m = list(m.groupby(m.dt.to_period("M")).max())
        ex = m if kind == "monthly" else [e for e in m if e.month in (3, 6, 9, 12)]
    out = []
    for a, b in zip(ex[:-1], ex[1:]):
        if kind == "weekly" and (b - a).days > 10:
            continue
        out.append((a, b))
    return out


def trade(d0, e, target, stopx):
    F = f_near(d0, e) or f_near(d0)
    if F is None:
        return None
    legs = []
    for t in ("CE", "PE"):
        P = OPT.get((d0, e, t)) or {}
        P = {k: v for k, v in P.items() if (k > F if t == "CE" else k < F)}
        if not P:
            return None
        k = min(P, key=lambda k: (abs(P[k] - target), -abs(k - F)))
        if P[k] > 2 * target or P[k] < 0.05:
            return None
        legs.append((t, k, P[k]))
    path = [d for d in days if d0 < d <= e]
    X = spot_at_expiry(e)
    if X is None or not path or path[-1] != e:
        return None
    pnl = 0.0; cost = 0.0; stopped = []
    for t, k, p in legs:
        fill = p - slip(p); cost += 20 + 0.001 * p * LOT + 0.0005 * p * LOT * 1.18
        out = None
        if stopx:
            for d in path[:-1]:
                q = (OPT.get((d, e, t)) or {}).get(k)
                if q is not None and q >= stopx * p:
                    out = q + slip(q); cost += 20 + 0.0005 * q * LOT * 1.18; stopped.append(t); break
        if out is None:
            out = max(X - k, 0) if t == "CE" else max(k - X, 0)
        pnl += fill - out
    ce, pe = legs[0], legs[1]
    return dict(d=d0, e=e, F=F, X=X, move=X / F - 1, kce=ce[1], kpe=pe[1], pce=ce[2], ppe=pe[2], otm_ce=ce[1] / F - 1, otm_pe=1 - pe[1] / F,
                iv=iv_proxy(d0, e, F), rs=pnl * LOT - cost, stopped=",".join(stopped))


def rep(lab, T):
    if T.empty:
        print(f"R| {lab}: no trades"); return
    r = T.rs; eq = r.cumsum(); dd = (eq - eq.cummax()).min(); yrs = max((T.e.max() - T.d.min()).days / 365.25, 0.5)
    since = lambda y: r[T.d >= f"{y}-01-01"].sum()  # noqa: E731
    worst = T.loc[r.idxmin()]
    by = r.groupby(T.d.dt.year).sum()
    print(f"R| {lab:40s} n {len(T):4d} | win {(r > 0).mean() * 100:4.1f}% | avg Rs {r.mean():7.0f} | Rs/yr {r.sum() / yrs:8.0f} ({r.sum() / yrs / 150000 * 100:5.1f}% on 1.5 L)"
          f" | worst Rs {r.min():8.0f} ({worst.d.date()} Nifty {worst.move * 100:+.1f}%) | max DD Rs {dd:8.0f} | since 2023 {since(2023):8.0f} | since 2025 {since(2025):8.0f}"
          f" | OTM call {T.otm_ce.median() * 100:.1f}% put {T.otm_pe.median() * 100:.1f}% | stopped {(T.stopped != '').mean() * 100:.0f}%", flush=True)
    print("R|      by year: " + ", ".join(f"{y} {v:+.0f}" for y, v in sorted(by.items(), reverse=True)), flush=True)


def main():
    print(f"R| data {pd.Timestamp(days[0]).date()} -> {pd.Timestamp(days[-1]).date()}, {len(days)} days", flush=True)
    for kind in ("weekly", "monthly", "quarterly"):
        C = cycles(kind); print(f"R| ===== {kind.upper()}: {len(C)} cycles", flush=True)
        for tgt in (1, 2, 3, 5, 10, 20):
            base = [x for x in (trade(a, b, tgt, None) for a, b in C) if x]
            if not base:
                print(f"R| {kind} Rs {tgt}: no strike in the data at that price"); continue
            avail = len(base) / max(len(C), 1) * 100
            for stopx in (None, 5, 3):
                T = pd.DataFrame(base if stopx is None else [x for x in (trade(a, b, tgt, stopx) for a, b in C) if x])
                for flt in ("all", "iv<20"):
                    S = T if flt == "all" else T[T.iv.fillna(99) < 20]
                    rep(f"{kind} Rs {tgt} {'no stop' if stopx is None else f'{stopx}x stop'} {flt} ({avail:.0f}% of cycles)", S)


if __name__ == "__main__":
    main()
