"""Edge Scout 14 Dec 2026, P3: Bulkowski's bump-and-run reversal (BARR) bottom, NSE + US daily. Bulkowski ranks it the
best-performing upward-breakout pattern in bull markets (thepatternsite.com, performance rank 1). Rule written from the
pattern's standard public definition, measured as below. Public textbook pattern; no rules of any live system.

Lead-in : sessions t-150..t-61. Fit a line to the closes, lift it to touch the highest high (the down trendline).
          It must fall 5-35% over the lead-in. Lead-in height = largest (line - low) in the lead-in.
Bump    : sessions t-60..t-1, all closes below the line; the lowest low sits >= RATIO x lead-in height below the line
          (RATIO 1.5 / 2 / 2.5) and is at least 10 sessions old.
Breakout: close(t) above the extended line (all earlier bump closes were below, so it is the first cross).
          Prefilter (also the CONTROL setup): close(t) is a 20-day closing high and >= 15% above the 60-day low.
Entry next open; stop = bump low, but never more than 15% below entry; exits close < 50 SMA or close < 21 EMA (next
open). Variant: breakout-day volume >= 1.5x its 50-day average (Bulkowski: heavy breakout volume helps).
1% risk, 10 slots, 20% cap; 0.4% round trip NSE / 0.1% US; stop first on a day that hits both.
Baselines: CONTROL (same rally, no trendline geometry, same stop and exits) and a random liquid stock on the same days."""
import numpy as np
import pandas as pd

from es_common import PILOT, ema, load_panel, portfolio, report, run_exit, sma

CFG = dict(NSE=dict(cost=0.004, minval=2e7, minpx=20), US=dict(cost=0.001, minval=2e7, minpx=5))


def run(market):
    cfg = CFG[market]
    P = load_panel(market, start="2013-01-01", limit=300 if PILOT else None)
    idx = P["C"].index; n = len(idx)
    O, H, L, C, V = (P[k].values for k in "OHLCV")
    val = (P["C"] * P["V"]).rolling(20, min_periods=15).mean().values
    print(f"R| {market} stocks {C.shape[1]} days {n}", flush=True)
    ev = []; ctl = []
    xl = np.arange(90, dtype=float); xm = xl.mean(); sxx = ((xl - xm) ** 2).sum()
    for j in range(C.shape[1]):
        o, h, l, c, v = O[:, j], H[:, j], L[:, j], C[:, j], V[:, j]
        if np.isfinite(c).sum() < 300:
            continue
        cs = pd.Series(c)
        c20 = cs.rolling(20, min_periods=20).max().values
        low60 = pd.Series(l).rolling(60, min_periods=60).min().values
        v50 = pd.Series(v).rolling(50, min_periods=40).mean().shift(1).values
        last_ctl = last_ev = -999
        for t in np.where((c >= c20) & (c >= 1.15 * low60))[0]:
            if t < 160 or t + 1 >= n or not (val[t, j] >= cfg["minval"]) or c[t] < cfg["minpx"] or not np.isfinite(o[t + 1]):
                continue
            vr = v[t] / v50[t] if v50[t] > 0 else np.nan
            if t - last_ctl >= 20:
                ctl.append((t, j, np.nanmin(l[t - 60:t]), vr)); last_ctl = t
            seg = c[t - 150:t - 60]
            if not np.isfinite(seg).all() or t - last_ev < 20:
                continue
            b = ((xl - xm) * (seg - seg.mean())).sum() / sxx
            if b >= 0:
                continue
            a = seg.mean() - b * xm
            off = np.nanmax(h[t - 150:t - 60] - (a + b * xl))
            line0 = a + off                                  # line value at t-150
            line = lambda i: line0 + b * (i - (t - 150))   # noqa: E731
            dec = line(t - 61) / line0 - 1 if line0 > 0 else 0
            if not (-0.35 <= dec <= -0.05):
                continue
            leadh = np.nanmax((a + off + b * xl) - l[t - 150:t - 60])
            ii = np.arange(t - 60, t)
            if not (c[ii] < line(ii)).all() or c[t] <= line(t):
                continue
            m = t - 60 + int(np.nanargmin(l[t - 60:t]))
            if m > t - 10 or leadh <= 0:
                continue
            ratio = (line(m) - l[m]) / leadh
            if ratio >= 1.5:
                ev.append((t, j, l[m], vr, ratio)); last_ev = t
    E = pd.DataFrame(ev, columns=["t", "j", "blow", "vr", "ratio"])
    K = pd.DataFrame(ctl, columns=["t", "j", "blow", "vr"])
    print(f"R| {market} BARR setups (ratio>=1.5) {len(E)}; control rallies {len(K)}", flush=True)
    s50 = {}; e21 = {}

    def lines(j):
        if j not in s50:
            s50[j] = sma(C[:, j], 50); e21[j] = ema(pd.Series(C[:, j]).ffill().to_numpy(), 21)
        return s50[j], e21[j]

    def trades(D, mode, rand=False, seed=1):
        rg = np.random.default_rng(seed); out = []
        for t, j, blow, rk in D[["t", "j", "blow", "rk"]].itertuples(index=False):
            t = int(t); j = int(j); e = t + 1
            if rand:
                ok = np.where((val[t] >= cfg["minval"]) & (C[t] >= cfg["minpx"]) & np.isfinite(O[e]))[0]
                px0 = O[e, j]
                if not np.isfinite(px0) or not len(ok):
                    continue
                jr = int(rg.choice(ok)); stop_pct = np.fmax(blow, px0 * 0.85) / px0
                j = jr; px = O[e, j]; stop = px * stop_pct
            else:
                px = O[e, j]; stop = np.fmax(blow, px * 0.85)
            if not np.isfinite(px) or not np.isfinite(stop) or stop >= px:
                continue
            a50, a21 = lines(j)
            x, xp = run_exit(O[:, j], H[:, j], L[:, j], C[:, j], e, px, stop, mode, e21=a21, s50=a50)
            out.append(dict(e=e, x=x, j=j, px=px, xp=xp, stop=stop, rk=rk if not rand else rg.random()))
        return out

    for mode in ("s50", "e21"):
        for r in (1.5, 2.0, 2.5):
            for vf in (False, True):
                D = E[(E.ratio >= r) & ((E.vr >= 1.5) if vf else True)].assign(rk=lambda d: d.ratio)
                T = trades(D, mode)
                eq, tr = portfolio(P["C"], T, cfg["cost"], start="2016-01-01")
                report(f"{market} BARR ratio>={r}{' vol1.5x' if vf else ''} exit {mode} (setups {len(D)})", eq, tr)
        Kd = K.assign(rk=lambda d: d.vr.fillna(0))
        eq, tr = portfolio(P["C"], trades(Kd, mode), cfg["cost"], start="2016-01-01")
        report(f"{market} CONTROL rally (20d closing high, +15% off 60d low) exit {mode}", eq, tr)
        D = E[E.ratio >= 2.0].assign(rk=lambda d: d.ratio)
        for sd in (1, 2):
            eq, tr = portfolio(P["C"], trades(D, mode, rand=True, seed=sd), cfg["cost"], start="2016-01-01")
            report(f"{market} RANDOM stock same days (ratio>=2 days) exit {mode} seed{sd}", eq, tr)


if __name__ == "__main__":
    for m in ("NSE", "US"):
        run(m)
