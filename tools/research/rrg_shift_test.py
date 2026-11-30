"""Rotation-chart (RRG) quadrant shifts: what happens AFTER a shift, from the day it changes (1 Dec 2026, Amritpal: "Check how a quadrant
shift performs thereafter like from lagging to improving etc from the day it changes").
Same formulas as the app (tools/sector_rrg.py): weekly RS-ratio = 100 x RS / 10-week avg RS, momentum = 3-week avg of 100 x ratio /
last week's ratio; daily RS-ratio vs the 50-day avg, momentum 5-day avg vs 10 days ago. Quadrant: Leading (>=100, >=100), Weakening
(>=100, <100), Lagging (<100, <100), Improving (<100, >=100).
A SHIFT = the quadrant at a completed week (day) differs from the one before. Result = the item's return RELATIVE to its benchmark from
that close to 4 / 8 / 13 weeks later (daily: 10 / 20 / 60 sessions), vs the average of all weeks (days) in the same universe.
Universes: India NSE sector indices vs Nifty 50 (local index_ohlcv, 2016 ->); with Yahoo (RRG=1 env not needed): US sector ETFs vs
S&P 500, ASX sectors vs ASX 200, US theme ETFs vs S&P 500, commodities vs DBC, coins vs BTC, world markets vs ACWI.
Periods newest first: last 2y, 2023+, all. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
import sector_rrg as SR  # noqa: E402

QS = ("Leading", "Weakening", "Lagging", "Improving")


def quad(r, m):
    return np.where((r >= 100) & (m >= 100), "Leading", np.where(r >= 100, "Weakening", np.where(m < 100, "Lagging", "Improving")))


def study(C, bench, avg, step, smooth, H):
    rs = 100 * C.div(bench, axis=0); ratio = 100 * rs / rs.rolling(avg).mean(); mom = (100 * ratio / ratio.shift(step)).rolling(smooth).mean()
    rel = C.div(bench, axis=0)
    rows = []
    for k in C.columns:
        r, m, p = ratio[k], mom[k], rel[k]
        ok = r.notna() & m.notna() & p.notna()
        r, m, p = r[ok], m[ok], p[ok]
        if len(r) < 30:
            continue
        q = quad(r.to_numpy(), m.to_numpy()); pv = p.to_numpy(); D = r.index
        for i in range(1, len(q)):
            row = dict(k=k, d=D[i], q=q[i], prev=q[i - 1])
            for h in H:
                row[f"f{h}"] = (pv[i + h] / pv[i] - 1) * 100 if i + h < len(pv) else np.nan
            rows.append(row)
    return pd.DataFrame(rows)


def report(name, X, H, unit):
    end = X.d.max()
    for a, lab in ((end - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2023-01-01"), "2023+"), (X.d.min(), "all")):
        Z = X[X.d >= a]
        base = " ".join(f"{h}{unit} {Z[f'f{h}'].mean():+.2f}%" for h in H)
        print(f"R| {name} {lab:7} | any {unit == 'w' and 'week' or 'day'}: {base}", flush=True)
        for frm, to in (("Lagging", "Improving"), ("Improving", "Leading"), ("Leading", "Weakening"), ("Weakening", "Lagging"),
                        ("Improving", "Lagging"), ("Weakening", "Leading"), ("Lagging", "Leading"), ("Leading", "Lagging")):
            s = Z[(Z.prev == frm) & (Z.q == to)]
            if len(s) < 5:
                continue
            cells = []
            for h in H:
                v = s[f"f{h}"].dropna()
                if len(v):
                    cells.append(f"{h}{unit} {v.mean():+.2f}% ({(v > 0).mean() * 100:.0f}% beat)")
            print(f"R|    {frm:9} -> {to:9} n {len(s):4} | " + " | ".join(cells), flush=True)
        for qq in QS:                                   # staying in a quadrant, for reference
            s = Z[(Z.prev == qq) & (Z.q == qq)]
            if len(s) >= 5:
                v = s[f"f{H[1]}"].dropna()
                print(f"R|    stays {qq:9}      n {len(s):4} | {H[1]}{unit} {v.mean():+.2f}% ({(v > 0).mean() * 100:.0f}% beat)", flush=True)


def run(name, C, bench):
    W = C.resample("W-FRI").last(); BW = bench.resample("W-FRI").last()
    report(name + " weekly", study(W, BW, 10, 1, 3, (4, 8, 13)), (4, 8, 13), "w")
    report(name + " daily", study(C, bench, 50, 10, 5, (10, 20, 60)), (10, 20, 60), "d")


def main():
    d = pd.read_csv("data/scan/index_ohlcv.csv.gz", parse_dates=["Date"])
    C = d.pivot_table(index="Date", columns="INDEX", values="Close").sort_index()
    bench = C["NIFTY 50"]; C = C[[k for k in SR.NAMES if k in C.columns]]
    run("India sectors", C, bench)
    if os.environ.get("LOCAL"):
        return
    import yfinance as yf
    import world_sector_rrg as WS
    for key, lab in (("US", "US sectors"), ("USTHEME", "US themes"), ("ASX", "ASX sectors"), ("COMM", "Commodities"), ("CRYPTO", "Coins vs BTC"),
                     ("WORLD", "World markets")):
        cfg = WS.CFG[key]; tick = list(cfg["names"]) + ([cfg["bench"][0]] if cfg["bench"][0] != "USD" else [])
        x = yf.download(tick, start="2014-01-01", auto_adjust=True, progress=False)["Close"]
        x.index = pd.to_datetime(x.index).tz_localize(None); x = x.dropna(how="all")
        b = x[cfg["bench"][0]].ffill(); Cx = x[[t for t in cfg["names"] if t in x.columns]].ffill()
        run(lab, Cx, b)


if __name__ == "__main__":
    main()
