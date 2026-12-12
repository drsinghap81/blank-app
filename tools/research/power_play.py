"""Edge Scout 12 Dec 2026, P1: Minervini "Power Play" (high tight flag), from his published description
(Trade Like a Stock Market Wizard): a stock that rises ~100%+ in about 8 weeks, then moves sideways 3-6 weeks
with a shallow pullback (<= 20-25%), bought on the breakout over the consolidation high.

Coded (no look-ahead; setup known at the close of day t, buy-stop on day t+1 only):
  consolidation: peak = highest high of the last 30 sessions, at least 10 sessions old (10-30 sessions sideways)
  pole        : peak high / lowest low of the POLE sessions before the peak >= 1 + RISE
  depth       : lowest low since the peak >= (1 - DEPTH) x peak high
  entry       : buy-stop at peak high x 1.001 next session (fills at the open on a gap up)
  stop        : max(consolidation low, entry x 0.90)
  exits       : e21 close < 21 EMA (next open) | s50 close < 50 SMA | half20 half at +20% then rest e21 (stop to entry)
Universe: today's listed stocks (survivors), liquid (20-day value >= Rs 2 cr NSE / $5 m US), price >= Rs 20 / $5.
Portfolio: 1% risk, 10 slots, 20% cap; cost 0.4% (NSE) / 0.1% (US) round trip.
Baseline: a random liquid stock entered at the same day's open with the same stop % and the same exit.
ENV: MARKET=NSE|US (default both in sequence)."""
import os

import numpy as np
import pandas as pd

from es_common import PILOT, ema, load_panel, portfolio, report, run_exit, sma

MKT = dict(NSE=dict(cost=0.004, minval=2e7, minpx=20), US=dict(cost=0.001, minval=5e6, minpx=5))


def setups(P, rise, pole, depth, minval, minpx):
    O, H, L, C = (P[k].values for k in "OHLC")
    val = (P["C"] * P["V"]).rolling(20, min_periods=15).mean().values
    n, m = C.shape
    out = []
    hh30 = P["H"].rolling(30, min_periods=30).max().values
    lo_w = P["L"].rolling(pole + 31, min_periods=pole).min().values          # quick pre-filter (necessary condition)
    for j in range(m):
        h, l, c, o = H[:, j], L[:, j], C[:, j], O[:, j]
        with np.errstate(invalid="ignore", divide="ignore"):
            cand = np.where((c >= minpx) & (val[:, j] >= minval) & (hh30[:, j] >= (1 + rise) * lo_w[:, j]))[0]
        busy = -1
        for t in cand:
            if t <= busy or t + 1 >= n or t < pole + 31:
                continue
            w = h[t - 29:t + 1]
            if np.isnan(w).any():
                continue
            pk = t - 29 + int(np.argmax(w))
            if t - pk + 1 < 10:
                continue
            lo_pole = np.nanmin(l[pk - pole:pk + 1])
            if not (lo_pole > 0 and h[pk] / lo_pole >= 1 + rise):
                continue
            clo = np.nanmin(l[pk:t + 1])
            if clo < (1 - depth) * h[pk]:
                continue
            lvl = h[pk] * 1.001
            if np.isnan(h[t + 1]) or h[t + 1] < lvl:
                continue
            px = max(o[t + 1], lvl)
            if px > lvl * 1.05:            # gap more than 5% over the pivot: skip (not chased)
                continue
            out.append(dict(e=t + 1, j=j, px=px, stop=max(clo, px * 0.90), rk=h[pk] / lo_pole))
            busy = t + 20
    return out


def with_exits(P, S, mode, rand=False, seed=1, minval=2e7, minpx=20):
    O, H, L, C = (P[k].values for k in "OHLC")
    rng = np.random.default_rng(seed)
    val = (P["C"] * P["V"]).rolling(20, min_periods=15).mean().values
    cache = {}
    T = []
    for s in S:
        j, e, px, stop = s["j"], s["e"], s["px"], s["stop"]
        if rand:
            ok = np.where((val[e - 1] >= minval) & (C[e - 1] >= minpx) & ~np.isnan(O[e]))[0]
            if not len(ok):
                continue
            j = int(rng.choice(ok)); f = stop / px; px = O[e, j]; stop = px * f
        if j not in cache:
            cache[j] = (ema(C[:, j], 21), sma(C[:, j], 50))
        e21, s50 = cache[j]
        x, xp = run_exit(O[:, j], H[:, j], L[:, j], C[:, j], e, px, stop, mode, e21=e21, s50=s50)
        T.append(dict(e=e, x=x, j=j, px=px, xp=xp, stop=stop, rk=s["rk"] if not rand else rng.random()))
    return T


def run(market):
    cfg = MKT[market]
    P = load_panel(market, start="2013-01-01", limit=300 if PILOT else None)
    print(f"R| {market} stocks {P['C'].shape[1]} to {P['C'].index[-1].date()}", flush=True)
    grid = [(1.0, 40, 0.20), (1.0, 40, 0.25), (0.7, 40, 0.20), (1.5, 40, 0.20), (1.0, 60, 0.20)]
    for rise, pole, depth in grid:
        S = setups(P, rise, pole, depth, cfg["minval"], cfg["minpx"])
        tag = f"{market} rise {int(rise * 100)}%/{pole}d depth {int(depth * 100)}%"
        print(f"R| {tag} | setups {len(S)}", flush=True)
        modes = ("e21", "s50", "half20") if (rise, pole, depth) == (1.0, 40, 0.20) else ("e21",)
        for mode in modes:
            T = with_exits(P, S, mode)
            eq, tr = portfolio(P["C"], T, cfg["cost"], start="2016-01-01")
            report(f"{tag} exit {mode}", eq, tr)
            if (rise, pole, depth) == (1.0, 40, 0.20):
                for sd in (1, 2, 3):
                    Tr = with_exits(P, S, mode, rand=True, seed=sd, minval=cfg["minval"], minpx=cfg["minpx"])
                    eqr, trr = portfolio(P["C"], Tr, cfg["cost"], start="2016-01-01")
                    report(f"{tag} exit {mode} RANDOM seed{sd}", eqr, trr)


if __name__ == "__main__":
    for mk in (os.environ.get("MARKET") or "NSE,US").split(","):
        run(mk)
