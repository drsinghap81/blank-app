"""Momentum and Cup 9/21 signals only when the sector re-enters (1 Dec 2026, Amritpal: "I will take 9/21 and momentum signals when
sectors re-enter. is it?" -> "yes" to a pilot).

Trades: the live Momentum (close confirm, C) and Cup 9/21 (wick close, B) entries (ath_confirm_test.trades_for), full NSE, 0.4% costs,
10-slot portfolio (ath_confirm_test.port); open trades marked at the last close.
Sector state at the fill, from the LAST COMPLETED WEEK before it (tracker sector indices vs Nifty 50, weekly app formulas), any tracker
sector containing the stock (today's approximate Nifty 500 sets - survivorship bias; other stocks have "no sector"):
  re2   = a sector re-entered (Weakening -> Leading) in the last 2 completed weeks
  rerun = a sector is Leading in a run that began with a re-entry (the quadrant before the run was Weakening)
Versions: every signal (live) | A re2 only | B rerun only | A', B' = same but stocks with no sector still taken |
C every signal, re-entry-sector signals first when several fill the same day (tilt, nothing skipped).
1 Dec 2026 (Amritpal: "have you came in and out of a stock, with sector changing ... how you have exited" -> "yes do a pilot first"):
hybrid exits - the system's own exit OR the sector turning red (Lagging) at a Friday close, whichever comes first (sell next open);
and OR the sector leaving Leading/Improving (amber or red). Sector = the one that qualified (re-entry), else the stock's first tracker sector.
Periods: START (default the last 2 years, the pilot); FULL=1 adds 2023+ and 2017+. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
from sector_rrg import NAMES  # noqa: E402
from sector_weights import nse_members  # noqa: E402

AC.KEEP_OPEN = True


def quads(W, B):
    rs = 100 * W.div(B, axis=0); ratio = 100 * rs / rs.rolling(10).mean(); mom = (100 * ratio / ratio.shift(1)).rolling(3).mean()
    q = np.where((ratio >= 100) & (mom >= 100), "L", np.where(ratio >= 100, "W", np.where(mom < 100, "G", "I")))
    return pd.DataFrame(q, index=W.index, columns=W.columns).where(ratio.notna() & mom.notna())


def port_tilt(X):
    """AC.port with same-day priority: re-entry-sector trades first"""
    return AC.port(X.assign(_p=~X.re2 & ~X.rerun).sort_values(["d", "_p", "sym"]).drop(columns="_p")) if len(X) else (0, 0)


def main():
    I = pd.read_csv("data/scan/index_ohlcv.csv.gz", parse_dates=["Date"]).pivot_table(index="Date", columns="INDEX", values="Close").sort_index()
    IW = I.resample("W-FRI").last(); nifty = I["NIFTY 50"].ffill()
    secs = [k for k in NAMES if k in IW.columns]; SQ = quads(IW[secs], IW["NIFTY 50"])
    RE2, RUN = {}, {}
    for k in secs:
        q = SQ[k]; re = (q == "L") & (q.shift(1) == "W")
        RE2[k] = re | re.shift(1, fill_value=False)
        run = pd.Series(False, index=q.index); on = False
        for i in range(1, len(q)):
            if q.iloc[i] == "L" and q.iloc[i - 1] != "L":
                on = q.iloc[i - 1] == "W"
            elif q.iloc[i] != "L":
                on = False
            run.iloc[i] = on and q.iloc[i] == "L"
        RUN[k] = run
    M, _mc, _u = nse_members(); inv = {v: k for k, v in NAMES.items()}
    secs_of = {}
    for nm, mem in M.items():
        if inv.get(nm) in secs:
            for s in mem:
                secs_of.setdefault(s, []).append(inv[nm])
    P = AC.load(); reg = {}
    T = []
    for s, x in P.items():
        try:
            T += AC.trades_for(s, x, reg)
        except Exception as e:  # noqa: BLE001
            print("err", s, e)
    T = pd.DataFrame(T)
    T = T[(T.d >= "2017-01-01") & (((T.sys == "tf") & (T.v == "B")) | ((T.sys == "mom") & (T.v == "C")))].copy().reset_index(drop=True)

    def flag(D, s, d):
        ks = secs_of.get(s)
        if not ks:
            return None
        i = SQ.index.searchsorted(d, side="left") - 1
        return bool(i >= 0 and any(bool(D[k].iloc[i]) for k in ks))
    T["has"] = [s in secs_of for s in T.sym]
    T["re2"] = [bool(flag(RE2, s, d)) for s, d in zip(T.sym, T.d)]
    T["rerun"] = [bool(flag(RUN, s, d)) for s, d in zip(T.sym, T.d)]
    def sec_for(s, d):
        ks = secs_of.get(s)
        if not ks:
            return None
        i = SQ.index.searchsorted(d, side="left") - 1
        for k in ks:
            if i >= 0 and (bool(RE2[k].iloc[i]) or bool(RUN[k].iloc[i])):
                return k
        return ks[0]
    T["sk"] = [sec_for(s, d) for s, d in zip(T.sym, T.d)]

    def hybrid(r, bad):
        if not isinstance(r.sk, str):
            return r.dx, r.ret
        q = SQ[r.sk]; o = P[r.sym].O
        for w in q.index[(q.index >= r.d) & (q.index < r.dx)]:
            if q.at[w] in bad:
                j = o.index.searchsorted(w, side="right")
                if j < len(o) and o.index[j] < r.dx:
                    return o.index[j], o.iloc[j] / r.e - 1 - AC.COST
                break
        return r.dx, r.ret
    for tag, bad in (("r", ("G",)), ("w", ("G", "W"))):
        hx = [hybrid(r, bad) for r in T.itertuples()]
        T["dx_" + tag] = [h[0] for h in hx]; T["ret_" + tag] = [h[1] for h in hx]
    last = T.dx.max()
    full = bool(os.environ.get("FULL"))
    start = pd.Timestamp(os.environ.get("START") or (last - pd.DateOffset(years=2)))
    pers = [(start, "last 2y" if not os.environ.get("START") else str(start.date()))] + ([(pd.Timestamp("2023-01-01"), "2023+"), (pd.Timestamp("2017-01-01"), "2017+")] if full else [])
    nf = nifty.reindex(pd.date_range(nifty.index[0], nifty.index[-1])).ffill()
    T["vs"] = T.ret - np.array([nf.asof(dx) / nf.asof(d - pd.Timedelta(days=1)) - 1 for d, dx in zip(T.d, T.dx)])
    for a, lab in pers:
        yrs = max((last - a).days / 365.25, 0.5)
        print(f"R| ---- {lab} (entries from {a.date()}); Nifty 50 {((nifty.iloc[-1] / nifty.asof(a)) ** (1 / yrs) - 1) * 100:+.1f}% a year", flush=True)
        for sysn, Z0 in (("both", T), ("Momentum", T[T.sys == "mom"]), ("Cup 9/21", T[T.sys == "tf"])):
            Z0 = Z0[Z0.d >= a]
            V = [("every signal (live)", Z0, AC.port), ("A sector re-entered 2 wk", Z0[Z0.re2], AC.port), ("B sector in re-entry run", Z0[Z0.rerun], AC.port),
                 ("A' A + no-sector stocks", Z0[Z0.re2 | ~Z0.has], AC.port), ("B' B + no-sector stocks", Z0[Z0.rerun | ~Z0.has], AC.port),
                 ("C every signal, re-entry first", Z0, port_tilt)]
            def hy(Z, t):
                Z = Z.assign(dx=Z["dx_" + t], ret=Z["ret_" + t])
                return Z.assign(vs=Z.ret - np.array([nf.asof(dx) / nf.asof(d - pd.Timedelta(days=1)) - 1 for d, dx in zip(Z.d, Z.dx)]))
            V += [("live + exit sector red", hy(Z0, "r"), AC.port), ("live + exit sector amber/red", hy(Z0, "w"), AC.port),
                  ("A + exit sector red", hy(Z0[Z0.re2], "r"), AC.port), ("B + exit sector red", hy(Z0[Z0.rerun], "r"), AC.port),
                  ("A' + exit sector red", hy(Z0[Z0.re2 | ~Z0.has], "r"), AC.port)]
            for vlab, Z, pf in V:
                if len(Z) < 3:
                    print(f"R| {sysn:8} {vlab:30} n {len(Z)}", flush=True); continue
                cg, dd = pf(Z)
                print(f"R| {sysn:8} {vlab:30} n {len(Z):4} hold {(Z.dx - Z.d).dt.days.mean():4.0f}d ({len(Z) / yrs:5.0f}/yr) | {cg:+6.1f}% a year, worst fall {dd:6.1f}% | avg trade {Z.ret.mean() * 100:+6.2f}% "
                      f"vs Nifty {Z.vs.mean() * 100:+6.2f} | up {(Z.ret > 0).mean() * 100:3.0f}%", flush=True)
            for g, Z in (("in a re-entry sector", Z0[Z0.re2 | Z0.rerun]), ("sector, not re-entry", Z0[Z0.has & ~Z0.re2 & ~Z0.rerun]), ("no sector", Z0[~Z0.has])):
                if len(Z):
                    print(f"R|   {sysn:8} trades {g:22} n {len(Z):4} | avg {Z.ret.mean() * 100:+6.2f}% | vs Nifty {Z.vs.mean() * 100:+6.2f} | up {(Z.ret > 0).mean() * 100:3.0f}%", flush=True)


if __name__ == "__main__":
    main()
