"""Bank Nifty weekly iron condor with a 'move and double' adjustment (12 Dec 2026, Amritpal: "check iron condor on banknifty, if my
selling strike becomes ATM I book losing side and move up by 500 points double quantity and so on. Check on weekly first").
Data: NSE bhavcopy Bank Nifty options + futures, nearest 3 expiries (branches opt-*), weekly expiries May 2016 -> Nov 2024 (NSE
stopped Bank Nifty weeklies in Nov 2024). End-of-day prices: a strike "becomes ATM" when the near future CLOSES within 0.25% of it
or beyond it; the adjustment is done at that close (intraday touches that reverse are not seen - EOD limitation).
Each week: enter at the close of the first session after the previous weekly expiry (4-6 days to expiry).
  Condor: short put / short call X% from the near future (rounded to 100), wings W% further out. 1 lot.
  Adjustment (the tested side): buy back the tested spread (book the loss), sell a new spread on the same side 500 points further
  out (short and wing both move 500), with DOUBLE the quantity of the spread just closed; repeat each time the new short is reached.
  The untested side is left alone. Variants: hold (no adjustment); move 500 at the same quantity; move 500 and double (Amritpal);
  double with a cap of 3 adjustments (max 8x); and the 500 points scaled to Bank Nifty's level (0.8% of the price).
Expiry: everything settles at intrinsic on the near future's expiry close. Prices: close if traded, else settle.
Costs: max(1 pt, 1% of premium) a leg per side. Rs per lot scaled to today's level (64,500 x 30 lot): points / F0 x 64,500 x 30.
Run locally: python bn_condor_double.py <dir with opt_*.csv.gz>"""
import glob, os, sys
import numpy as np, pandas as pd

D = sys.argv[1] if len(sys.argv) > 1 else "opt"
df = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in sorted(glob.glob(os.path.join(D, "opt_*.csv.gz")))])
df = df[(df.SYMBOL == "BANKNIFTY") & (df.Date >= "2016-05-01")].copy()
df["PX"] = np.where(df.VOL > 0, df.CLOSE, df.SETTLE)
fut = df[df.INST == "FUT"].sort_values(["Date", "EXPIRY"]); opt = df[df.INST == "OPT"]
P = {(r.Date, r.EXPIRY, r.STRIKE, r.TYPE): r.PX for r in opt[["Date", "EXPIRY", "STRIKE", "TYPE", "PX"]].itertuples(index=False)}
NF = fut.groupby("Date").PX.first().to_dict()          # near future close each day
days = sorted(NF); exps = sorted(opt.EXPIRY.unique())
TODAY, LOT = 64500, 30


def px(d, e, k, t, F):
    v = P.get((d, e, k, t))
    if v is None:                                          # missing strike: intrinsic + nothing (rare, far wings)
        v = max(k - F, 0) if t == "PE" else max(F - k, 0)
    return v


def cost(p):
    return max(1.0, 0.01 * p)


def week(e0, e1, X, W, mode, step_pct=None, cap=None):
    """one weekly condor from the session after expiry e0 to expiry e1 -> (points pnl, F0, max multiplier, adjustments)"""
    d_in = [d for d in days if e0 < d <= e1]
    if len(d_in) < 2 or e1 not in NF:
        return None
    d0 = d_in[0]; F0 = NF[d0]; r100 = lambda x: round(x / 100) * 100  # noqa: E731
    sp, sc = r100(F0 * (1 - X)), r100(F0 * (1 + X)); wd = max(100, r100(F0 * W))
    legs = []   # (type, strike, qty signed: -sell +buy, entry price)
    pnl = 0.0

    def open_spread(d, side, short, q):
        nonlocal pnl
        lk = short - wd if side == "PE" else short + wd
        for k, s in ((short, -q), (lk, q)):
            p = px(d, e1, k, side, NF[d]); legs.append([side, k, s, p]); pnl -= cost(p) * abs(s)

    open_spread(d0, "PE", sp, 1); open_spread(d0, "CE", sc, 1)
    short = {"PE": sp, "CE": sc}; mult = {"PE": 1, "CE": 1}; adj = 0; mx = 1
    for d in d_in[1:]:
        if d == e1 or mode == "hold":
            continue
        F = NF[d]
        for side in ("PE", "CE"):
            k = short[side]
            hit = (F <= k * 1.0025) if side == "PE" else (F >= k * 0.9975)
            if not hit or (cap is not None and adj >= cap):
                continue
            # book the tested spread
            keep = []
            for lg in legs:
                if lg[0] == side:
                    p = px(d, e1, lg[1], side, F); pnl += (p - lg[3]) * lg[2]; pnl -= cost(p) * abs(lg[2])
                else:
                    keep.append(lg)
            legs[:] = keep
            step = r100(F * step_pct) if step_pct else 500
            new = k - step if side == "PE" else k + step
            q = mult[side] * (2 if mode in ("double", "double_cap") else 1)
            open_spread(d, side, new, q); short[side] = new; mult[side] = q; adj += 1; mx = max(mx, q)
    Fx = NF[e1]
    for t, k, s, p in legs:
        v = max(k - Fx, 0) if t == "PE" else max(Fx - k, 0)
        pnl += (v - p) * s
    return pnl, F0, mx, adj


def run(X, W, mode, step_pct=None, cap=None):
    out = []
    for e0, e1 in zip(exps[:-1], exps[1:]):
        if (e1 - e0).days > 8 or e1 > pd.Timestamp("2024-11-30"):
            continue                                      # weekly cycles only
        r = week(e0, e1, X, W, mode, step_pct, cap)
        if r:
            pnl, F0, mx, adj = r
            out.append(dict(d=e1, pts=pnl, rs=pnl / F0 * TODAY * LOT, mx=mx, adj=adj))
    return pd.DataFrame(out)


def rep(lab, T):
    r = T.rs; eq = r.cumsum(); dd = (eq - eq.cummax()).min(); yrs = (T.d.iloc[-1] - T.d.iloc[0]).days / 365.25
    by = r.groupby(T.d.dt.year).sum()
    print(f"R| {lab:44s} | {len(T)} weeks, won {(r > 0).mean() * 100:.0f}%, Rs {r.sum() / yrs:+,.0f} a year, worst week Rs {r.min():+,.0f}, worst fall Rs {dd:+,.0f}, "
          f"adjusted {(T.adj > 0).mean() * 100:.0f}% of weeks, biggest size {int(T.mx.max())}x lots (>=8x in {(T.mx >= 8).sum()} weeks)")
    print("R|      by year (newest first): " + ", ".join(f"{y} {v:+,.0f}" for y, v in sorted(by.items(), reverse=True)))


print(f"R| Bank Nifty {df.Date.min().date()} -> {df.Date.max().date()}")
for X, W in ((0.015, 0.01), (0.01, 0.01), (0.025, 0.015)):
    print(f"R| ---- shorts {X * 100:.1f}% out, wings {W * 100:.1f}% ----")
    rep("hold (no adjustment)", run(X, W, "hold"))
    rep("move 500, same quantity", run(X, W, "move"))
    rep("move 500, DOUBLE quantity (Amritpal)", run(X, W, "double"))
    rep("move 500, double, max 3 adjustments (8x)", run(X, W, "double_cap", cap=3))
    rep("move 0.8% of price, double", run(X, W, "double", step_pct=0.008))
