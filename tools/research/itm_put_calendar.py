"""ITM put calendar + short OTM call on Nifty ("ITMPC", 12 Dec 2026, Amritpal sent an Opstra screen: sell Dec 26800 PE, buy Jan
26800 PE, sell Dec 26800 CE with Nifty ~25,920, 17 days to the Dec expiry -> "Yes" to a backtest on real Nifty option prices).
Data: NSE F&O bhavcopy, Nifty monthly options + futures (repo branches optm-*, nearest 3 monthly expiries, strikes +-12%), 2010 -> Oct 2026.
Each month: enter at the close ~17 calendar days before the near monthly expiry (the first session with <= 17 days left).
  strike K = near future x (1 + ITM%) rounded to 100 (50 before 2016); legs: SELL near PE K, BUY next-month PE K, SELL near CE K.
  Exit at the near expiry close: near legs at intrinsic value (near future's expiry close), next-month put at its close that day.
Price = close if traded that day, else settle. Costs: 1.5 pts a leg per side + 0.05% of premium. P&L in Nifty points and Rs for
1 lot of 65 (today's lot). Variants: ITM 2% / 3.4% (the screen) / 5%; with and without the short call; plain put calendar.
Newest first. Run locally: python itm_put_calendar.py <dir with opt_*.csv.gz>"""
import glob, os, sys
import numpy as np, pandas as pd

D = sys.argv[1] if len(sys.argv) > 1 else "opt"
df = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in sorted(glob.glob(os.path.join(D, "opt_*.csv.gz")))])
df = df[df.SYMBOL == "NIFTY"].copy()
df["PX"] = np.where(df.VOL > 0, df.CLOSE, df.SETTLE)
fut = df[df.INST == "FUT"]; opt = df[df.INST == "OPT"]
P = {(r.Date, r.EXPIRY, r.STRIKE, r.TYPE): r.PX for r in opt[["Date", "EXPIRY", "STRIKE", "TYPE", "PX"]].itertuples(index=False)}
F = {(r.Date, r.EXPIRY): r.PX for r in fut[["Date", "EXPIRY", "PX"]].itertuples(index=False)}
days = sorted(df.Date.unique()); exps = sorted(fut.EXPIRY.unique())
LOT, COST = 65, 1.5


def run(itm, with_call, calendar=True):
    out = []
    for k, ex in enumerate(exps[:-1]):
        nx = exps[k + 1]
        ent = [d for d in days if 0 < (ex - d).days <= 17]
        if not ent or ex not in days:
            continue
        d0 = ent[0]; f0 = F.get((d0, ex))
        if f0 is None:
            continue
        step = 100 if d0 >= pd.Timestamp("2016-01-01") else 50
        K = round(f0 * (1 + itm) / step) * step
        pn, pf, cn = P.get((d0, ex, K, "PE")), P.get((d0, nx, K, "PE")), P.get((d0, ex, K, "CE"))
        if pn is None or (calendar and pf is None) or (with_call and cn is None):
            continue
        fx = F.get((ex, ex))
        pf1 = P.get((ex, nx, K, "PE")) if calendar else 0
        if fx is None or (calendar and pf1 is None):
            continue
        pnl = (pn - max(K - fx, 0))                                   # short near put
        legs = 1
        if calendar:
            pnl += pf1 - pf; legs += 1                                # long next-month put
        if with_call:
            pnl += cn - max(fx - K, 0); legs += 1                     # short near call
        cost = legs * COST + 0.0005 * (pn + (pf + pf1 if calendar else 0) + (cn if with_call else 0)) + (1 if calendar else 0) * COST
        out.append(dict(d=d0, ex=ex, f0=f0, K=K, fx=fx, move=fx / f0 - 1, pts=pnl - cost))
    return pd.DataFrame(out)


def rep(lab, T):
    if T.empty:
        print(f"R| {lab}: no trades"); return
    r = T.pts * LOT; eq = r.cumsum(); dd = (eq - eq.cummax()).min()
    by = r.groupby(T.d.dt.year).sum()
    since = lambda y: r[T.d >= f"{y}-01-01"].sum()  # noqa: E731
    up = T[T.move > 0.03]
    print(f"R| {lab} | {len(T)} trades, won {(r > 0).mean() * 100:.0f}%, avg Rs {r.mean():+,.0f}, total Rs {r.sum():+,.0f}, worst Rs {r.min():+,.0f}, "
          f"worst fall Rs {dd:+,.0f} | since 2023 Rs {since(2023):+,.0f}, last 12 trades Rs {r.tail(12).sum():+,.0f} | months Nifty rose >3%: {len(up)}, avg Rs {(up.pts * LOT).mean():+,.0f}")
    print("R|      by year (newest first): " + ", ".join(f"{y} {v:+,.0f}" for y, v in sorted(by.items(), reverse=True)))


print(f"R| Nifty monthly options {df.Date.min().date()} -> {df.Date.max().date()}, {len(exps)} expiries")
for itm in (0.034, 0.02, 0.05):
    rep(f"ITM {itm * 100:.1f}% put calendar + short call (screen)", run(itm, True))
    rep(f"ITM {itm * 100:.1f}% put calendar only            ", run(itm, False))
