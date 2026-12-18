"""Edge Scout 19 Dec 2026, P3b: could P3's BTST option trade (buy the ATM option with a strong close, sell next morning) be filled live?
Index 1-minute bars (public GitHub data, see velez_bars.py) + NSE option bhavcopy.
Step 1: which time does the bhavcopy option CLOSE stand for (slope of the parity forward on the last-half-hour index move)?
Step 2: signal as known at 15:20; entry = close shifted by 0.5 delta to 15:20; exit = open shifted by 0.5 delta to 09:20. R| lines."""
import numpy as np
import pandas as pd

from overnight_opts import load_retry, nights, ohlc, show
from velez_bars import kite, techno
from vrp_weekly import LOT

T23 = pd.Timestamp("2023-01-01")


def daily(x):
    m = x.index.hour * 60 + x.index.minute; x = x[(m >= 555) & (m < 930)]; m = x.index.hour * 60 + x.index.minute; rows = {}
    for d, g in x.groupby(x.index.normalize()):
        k = (g.index.hour * 60 + g.index.minute).to_numpy(); c = g.c.to_numpy()
        if k[0] != 555 or k[-1] < 925 or len(g) < 350:                            # full sessions only
            continue
        a = k <= 919; e = (k >= 900)                                              # bar 15:19 closes at 15:20
        rows[d] = dict(o915=g.o.iloc[0], s920=c[k <= 559][-1], s1520=c[a][-1], hi=g.h.to_numpy()[a].max(), lo=g.l.to_numpy()[a].min(),
                       avg30=c[e].mean(), last=c[-1])
    D = pd.DataFrame(rows).T; D["pl"] = D["last"].shift(1); D["n920"] = D.s920.shift(-1); D["no"] = D.o915.shift(-1); D["nd"] = D.index.to_series().shift(-1)
    D["ret"] = D.s1520 / D.pl - 1; D["rp"] = (D.s1520 - D.lo) / (D.hi - D.lo).clip(lower=1e-9)
    return D


def main():
    n1 = kite("index_1min/nifty50_1min_kite_2015-2026.csv.gz"); n2 = techno("nifty50-historical-data", "NIFTY50")
    IX = {"NIFTY": pd.concat([n1, n2[n2.index > n1.index[-1]]]), "BANKNIFTY": techno("banknifty-historical-data", "BANKNIFTY")}
    O = load_retry()
    for sym in ("NIFTY", "BANKNIFTY"):
        lot = LOT[sym]; M = daily(IX[sym]); d = O[O.SYMBOL == sym]
        d = d[d.Date >= "2019-02-01"] if sym == "NIFTY" else d[(d.Date >= "2021-08-01") & (d.Date <= "2024-11-30")]
        for mv in (0.5, 1.0):                                                     # raw index drift 15:20 -> 09:20
            sg = np.where((M.ret >= mv / 100) & (M.rp >= .8), 1, np.where((M.ret <= -mv / 100) & (M.rp <= .2), -1, 0))
            z = pd.DataFrame(dict(s=sg, g=sg * (M.n920 / M.s1520 - 1) * 1e4, g2=sg * (M.no / M["last"] - 1) * 1e4))[sg != 0].dropna()
            for lab, p in (("<2023", z[z.index < T23]), ("2023+", z[z.index >= T23]), ("L12", z[z.index >= z.index[-1] - pd.Timedelta(days=365)])):
                print(f"R| {sym} index drift M{mv} {lab}: n {len(p)} 15:20->09:20 {p.g.mean():+.1f} bp (t {p.g.mean() / p.g.std() * len(p) ** .5:+.1f}); last->open {p.g2.mean():+.1f} bp; long {p.g[p.s > 0].mean():+.1f} short {p.g[p.s < 0].mean():+.1f}", flush=True)
        N = nights(d, ohlc(sym), sym); N = N[N.k == 0].set_index("t", drop=False); N.index.name = None
        N = N.join(M, rsuffix="_m").dropna(subset=["s1520", "n920"]); N = N[N.nd == N.t1]
        y = N.c0 - N.p0 + N.K - N.avg30; x = N["last"] - N.avg30
        for lab, f in (("all", x.abs() >= 0), ("big last half hour", x.abs() > x.abs().quantile(.8))):
            b = np.polyfit(x[f], y[f], 1); print(f"R| {sym} option CLOSE timing ({lab}): slope {b[0]:.2f} (1 = last trade, 0 = 30-min average), n {f.sum()}", flush=True)
        for yr, g in N.groupby(N.t.dt.year):
            xx = g["last"] - g.avg30; print(f"R| {sym} slope {yr}: {np.polyfit(xx, g.c0 - g.p0 + g.K - g.avg30, 1)[0]:.2f}", flush=True)
        slope = np.polyfit(x, y, 1)[0]; ref = N["last"] if slope > 0.5 else N.avg30
        od = 20 / lot; buy = lambda v: 0.5 + 0.005 * v + od  # noqa: E731
        for mv in (0.5, 1.0):
            for name, r, rp in (("signal at close (P3)", N.ret, N.rp), ("signal at 15:20", N.ret_m, N.rp_m)):
                sg = np.where((r >= mv / 100) & (rp >= .8), 1, np.where((r <= -mv / 100) & (rp <= .2), -1, 0)); w = N[sg != 0].copy(); s = sg[sg != 0]
                q0 = np.where(s > 0, w.c0, w.p0); v = np.where(s > 0, w.C_open, w.P_open)
                q1 = (v + q0 + buy(q0) + 0.5 + od) / (1 - 0.006)                  # recover the option's open from P3's net result
                w["pr"] = q0; w["cap"] = q0; w["a_print"] = v
                e = np.maximum(q0 + 0.5 * s * (w.s1520 - ref[w.index]), 0.05); xo = np.maximum(q1 + 0.5 * s * (w.n920 - w.no), 0.05)
                w["b_entry1520"] = q1 - e - buy(e) - buy(q1) - 0.001 * q1; w["c_both"] = xo - e - buy(e) - buy(xo) - 0.001 * xo
                for col in ("a_print", "b_entry1520", "c_both"):
                    show(f"{sym} M{mv} {name} {col}", w, col, lot, "pr")


if __name__ == "__main__":
    main()
