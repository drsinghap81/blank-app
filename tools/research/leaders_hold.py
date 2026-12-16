"""Minervini "follow the leaders" test (17 Dec 2026, Amritpal, after Trade Like a Stock Market Wizard ch. 9, PCYC vs Nasdaq 2010).
Idea: in a market correction, stocks that do NOT make a new low when the index does are the next leaders; buy their breakout once
the market turns.

Corrections: Nifty 50 closes >= TH below its 252-day high (TH = 8%; 5% variant). Everything is known on the day (no look-ahead).
On each day the Nifty closes at a new low of the correction, every liquid stock (20-day value >= Rs 10 cr, price >= 100) is put in a group
(updated at every new index low):
  HOLD   : stock above its own lowest close of the correction up to 5 sessions earlier (no undercut) AND fell less than the Nifty
           from its own high since the Nifty peak
  STRONG : HOLD and fell at most half as much as the Nifty
  LAG    : fell at least twice as much as the Nifty (control)
  ALL    : every liquid stock (control: same breakouts, no filter)
Market turn: Nifty closes above its 21-day EMA and >= 3% above the correction low; entries allowed for 60 sessions after the turn
(a new index low resets the turn).
Entry: the stock's first close above its prior 20-session high in that window (TIGHT = that 20-session range <= 15%, also any range);
buy at the next close (as the Market Strength tests), 0.5% round-trip cost. One trade per stock per correction.
Exits: chand = 3 x ATR14 chandelier on closes or 40 sessions; e21 = close below the 21-day EMA after 3 days or an 8% stop.
Prints per-trade stats per group (return, vs Nifty over the same days, win %), per correction newest first, and a 10-slot book."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import flag_volume as FV  # noqa: E402
import ms_scans as MS  # noqa: E402

COST = 0.005


def episodes(nif, th):
    """per day: episode id (peak date), new-low flag, turn-window flag, correction depth so far."""
    c = nif.to_numpy(); D = nif.index; n = len(c)
    pk252 = nif.rolling(252, min_periods=60).max().to_numpy(); e21 = MS.ema(c, 21)
    ep = [None] * n; newlow = np.zeros(n, bool); window = np.zeros(n, bool); depth = np.zeros(n)
    cur = None; low = None; turn_i = None; peak_i = None
    for t in range(60, n):
        if cur is None and c[t] <= pk252[t] * (1 - th):
            b0 = max(0, t - 251); peak_i = b0 + int(np.argmax(c[b0:t + 1])); cur = D[peak_i]; low = c[t]; turn_i = None
        if cur is not None:
            if c[t] >= c[peak_i] and t > peak_i:                      # back at the old high: correction over
                cur = None; continue
            ep[t] = cur; depth[t] = 1 - min(low, c[t]) / c[peak_i]
            if c[t] < low or (c[t] == low):
                low = c[t]; newlow[t] = True; turn_i = None
            if turn_i is None and c[t] > e21[t] and c[t] >= low * 1.03:
                turn_i = t
            if turn_i is not None and t - turn_i <= 60:
                window[t] = True
    return ep, newlow, window, depth, peak_i


def main():
    P = FV.load()
    nif = yf.download("^NSEI", start="2015-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    nif.index = pd.to_datetime(nif.index).tz_localize(None)
    print(f"R| stocks {len(P)}", flush=True)
    for th in (0.08, 0.05):
        ep, newlow, window, depth, _ = episodes(nif, th)
        E = pd.DataFrame(dict(ep=ep, nl=newlow, win=window, dep=depth), index=nif.index)
        eps = E.dropna(subset=["ep"]).groupby("ep").agg(start=("ep", "first"), end=("dep", lambda s: s.index[-1]), depth=("dep", "max"),
                                                       nlow=("nl", "sum"), win=("win", "sum"))
        print(f"R| ===== corrections >= {th * 100:.0f}%: {len(eps)}", flush=True)
        for k, r in eps.iloc[::-1].iterrows():
            print(f"R|   from {k.date()} to {r.end.date()}: deepest {r.depth * 100:.1f}%, entry-window days {int(r.win)}", flush=True)
        rows = []
        for s, x in P.items():
            x = x[x.index >= "2015-06-01"]
            o, h, l, c, v = (x[k].to_numpy(float) for k in ("OPEN", "HIGH", "LOW", "CLOSE", "VOL")); D = x.index; n = len(c)
            if n < 300:
                continue
            Ex = E.reindex(D); EP = Ex.ep.to_numpy(); NL = Ex.nl.fillna(False).to_numpy(); WN = Ex.win.fillna(False).to_numpy()
            NI = nif.reindex(D).ffill().to_numpy()
            val = MS.sma(c * v, 20) / 1e7; A = MS.atr(h, l, c); e10, e21 = MS.ema(c, 10), MS.ema(c, 21)
            hi20 = MS.rolling_max(h, 20); lo20 = -MS.rolling_max(-l, 20)
            grp = {}; done = set(); ep_start = {}
            for t in range(260, n - 1):
                e_ = EP[t]
                if e_ is None or (isinstance(e_, float) and np.isnan(e_)):
                    continue
                if e_ not in ep_start:
                    ep_start[e_] = D.searchsorted(e_)
                p0 = ep_start[e_]
                if NL[t] and t - p0 >= 10:
                    ni_dd = 1 - NI[t] / np.nanmax(NI[p0:t + 1])
                    s_dd = 1 - c[t] / c[p0:t + 1].max()
                    no_undercut = c[t] > c[p0:t - 4].min()
                    g = set()
                    if no_undercut and s_dd < ni_dd:
                        g.add("HOLD")
                        if s_dd <= ni_dd / 2:
                            g.add("STRONG")
                    if s_dd >= 2 * ni_dd:
                        g.add("LAG")
                    grp[e_] = g
                if not WN[t] or e_ in done or val[t] < 10 or c[t] < 100:
                    continue
                if c[t] > hi20[t - 1] and c[t - 1] <= hi20[t - 2]:
                    done.add(e_)
                    tight = hi20[t - 1] / lo20[t - 1] - 1 <= 0.15
                    j = t + 1
                    for kind in ("chand", "ema21"):
                        k, px = MS.exit_walk(o, h, l, c, A, e10, e21, j, kind, None)
                        r = px / c[j] - 1 - COST; b = NI[k] / NI[j] - 1
                        for G in grp.get(e_, set()) | {"ALL"}:
                            rows.append(dict(th=th, ep=e_, grp=G, tight=tight, exit=kind, sym=s, entry=D[j], xd=D[k], e=c[j], ret=r, vs=r - b,
                                             days=k - j, open=k == n - 1, rs=0))
        T = pd.DataFrame(rows)
        if T.empty:
            continue
        def line(lab, Z):
            if len(Z) < 5:
                print(f"R|     {lab:30s} n {len(Z)}", flush=True); return
            pf = Z.ret[Z.ret > 0].sum() / max(1e-9, -Z.ret[Z.ret < 0].sum())
            print(f"R|     {lab:30s} n {len(Z):4d} | win {(Z.ret > 0).mean() * 100:3.0f}% | avg {Z.ret.mean() * 100:+6.2f}% | vs Nifty {Z.vs.mean() * 100:+6.2f}% "
                  f"(beat {(Z.vs > 0).mean() * 100:3.0f}%) | PF {pf:4.2f} | hold {Z.days.median():.0f}d", flush=True)
        for kind in ("chand", "ema21"):
            for tight in (True, None):
                Z0 = T[(T.exit == kind) & ((T.tight == True) if tight else True)]  # noqa: E712
                print(f"R| --- {th * 100:.0f}% corrections, exit {kind}, {'tight base (<=15%)' if tight else 'any 20-day breakout'}: all corrections", flush=True)
                for G in ("STRONG", "HOLD", "ALL", "LAG"):
                    line(G, Z0[Z0.grp == G])
                if kind == "chand" and tight is None:
                    print("R|   per correction (newest first):", flush=True)
                    for e_ in sorted(Z0.ep.unique(), reverse=True):
                        Z1 = Z0[Z0.ep == e_]
                        for G in ("STRONG", "HOLD", "ALL", "LAG"):
                            line(f"{pd.Timestamp(e_).date()} {G}", Z1[Z1.grp == G])
        # 10-slot book from 2016-07 (cash between corrections), chand exit, any breakout
        C = {s: x.CLOSE.to_dict() for s, x in P.items()}
        days = sorted(set().union(*[set(x.index) for x in P.values()])); days = [d for d in days if d >= pd.Timestamp("2016-07-01")]
        for G in ("STRONG", "HOLD", "ALL", "LAG"):
            Z = T[(T.exit == "chand") & (T.grp == G)].rename(columns={"xd": "exit_"}).copy()
            Z["exit"] = Z.exit_; Z["rs"] = -Z.vs * 0
            eq = MS.portfolio(Z[Z.entry >= "2016-07-01"], C, days); cg, md = MS.stats(eq)
            yr = eq.resample("YE").last().pct_change().dropna() * 100
            print(f"R|   book {G:7s} (10 slots, cash between corrections) {cg:+5.1f}%/yr worst {md:5.1f}% | " +
                  " ".join(f"{d.year}:{v:+.0f}" for d, v in yr.iloc[::-1].items()), flush=True)


if __name__ == "__main__":
    main()
