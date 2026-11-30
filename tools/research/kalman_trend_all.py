"""Kalman Breakout Bands + trend gate on ALL assets (30 Nov 2026, Amritpal: "Recheck the trend version on all assets including stocks").
Kalman as live (Q 0.02/0.001 R 200, bands 2.6 x MAE(100), stop low - 3 x ATR(100) trailing; signal at the close, entry next open; an
opposite allowed signal closes and reverses). Gates (same chart, at the signal close):
  NONE  no gate              T200  close vs the 200 SMA
  SLOPE close above a rising / below a falling 200 SMA (vs 20 bars ago)   CROSS 50 EMA vs 200 SMA
Sides: BUY (long only, gate on buys) and BOTH (buys only in an uptrend, sells only in a downtrend).
  1. BTC / ETH 4-hour on CoinDCX candles (what the live bot trades; hourly from 2022 -> 4-hour) and on Binance (2020 ->)
  2. 10 more coins, Binance 4-hour 2020 ->
  3. Indices / commodities daily (Yahoo 2007 ->): Nifty, Bank Nifty, Sensex, S&P 500, Nasdaq 100, gold, silver, crude
  4. NSE stocks daily (>= Rs 10 cr/day, 2008 ->): per trade, and a 10-slot portfolio of the buys; SELLS only on F&O stocks
     (data/universe/fno_stocks.csv = today's list, so some survivorship)
One position at a time per asset, equity marked at each close. Costs: crypto 0.15%, index/commodity 0.05%, stocks 0.2%. Prints R| lines."""
import os
import sys
from datetime import date

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bb_walk_trend as BW  # noqa: E402
import ema_band_ath as E  # noqa: E402
import scalp_crypto as SC  # noqa: E402
import ut_bot_crypto as u  # noqa: E402

G4 = ("NONE", "T200", "SLOPE", "CROSS")


def books(o, h, l, c):
    G = BW.gates(c); ones = np.ones(len(c), bool); zero = np.zeros(len(c), bool); out = []
    for g in G4:
        gl, gs = G[g]
        out.append((f"BUY  {g:5}", BW.kal(o, h, l, c, gl if g != "NONE" else ones, zero)))
        out.append((f"BOTH {g:5}", BW.kal(o, h, l, c, gl, gs)))
    return out


def show(name, o, h, l, c, D, cost, P):
    print(f"R| ===== {name} ({D[0]:%Y-%m-%d} -> {D[-1]:%Y-%m-%d}, cost {cost * 100:.2f}%)", flush=True)
    m0 = D >= P[0][0]; hold = c / c[m0][0]
    print(f"R|   hold        | " + " | ".join(f"{lab}: {BW.pstat(hold, D, a)}" for a, lab in P), flush=True)
    res = {}
    for nm, tr in books(o, h, l, c):
        eq = BW.curve(tr, c, cost); res[nm] = eq
        r = np.array([t[2] * (t[4] / t[3] - 1) - cost for t in tr if D[t[0]] >= P[0][0]]) if tr else np.zeros(1)
        print(f"R|   {nm} | " + " | ".join(f"{lab}: {BW.pstat(eq, D, a)}" for a, lab in P) + f" | {len(r)} tr won {(r > 0).mean() * 100 if len(r) else 0:.0f}%", flush=True)
    return res


def cg_of(eq, D, a):
    m = D >= a; z = eq[m] / eq[m][0]; yrs = (D[-1] - D[m][0]).days / 365.25
    return (z[-1] ** (1 / yrs) - 1) * 100 if z[-1] > 0 else -100, (z / np.maximum.accumulate(z) - 1).min() * 100


def main():
    # 1. live data: CoinDCX
    for coin, pair in u.ct.PAIRS.items():
        d1 = u.fetch(pair, "1D", u.NOW - 2000 * 86400, 400)
        h1 = u.fetch(pair, "60", int(d1.index[0].timestamp()), 20)
        x = u.group(h1, "4h"); x = x[(x.High >= x.Low) & (x.Low > 0)]
        o, h, l, c = (x[k].to_numpy(float) for k in ("Open", "High", "Low", "Close")); D = x.index
        P = [(D[220], "whole"), (pd.Timestamp("2025-01-01"), "2025-26"), (D[-1] - pd.DateOffset(years=1), "last 12m")]
        show(f"{coin} 4-hour CoinDCX", o, h, l, c, D, 0.0015, P)
    # 1b/2. Binance 4-hour
    summ = {}
    for s in ("BTC ETH SOL BNB XRP ADA DOGE AVAX LINK LTC DOT TRX").split():
        try:
            x = SC.load(s + "USDT", "4h", date(2020, 1, 1)); x = x[(x.h >= x.l) & (x.l > 0)]
        except Exception as ex:  # noqa: BLE001
            print(f"R| {s}: {ex}", flush=True); continue
        o, h, l, c = (x[k].to_numpy(float) for k in "ohlc"); D = x.index
        P = [(D[220], "whole"), (pd.Timestamp("2023-01-01"), "2023-26"), (pd.Timestamp("2025-01-01"), "2025-26"), (D[-1] - pd.DateOffset(years=1), "last 12m")]
        res = show(f"{s} 4-hour Binance", o, h, l, c, D, 0.0015, P)
        for nm, eq in res.items():
            summ.setdefault(nm, []).append((s, *cg_of(eq, D, P[0][0]), cg_of(eq, D, pd.Timestamp("2025-01-01"))[0]))
    print("R| ===== COIN SUMMARY (12 coins, Binance 4-hour): median CAGR whole / worst fall / 2025-26, coins positive", flush=True)
    for nm, L in summ.items():
        a = np.array([z[1:] for z in L])
        print(f"R|   {nm} | median {np.median(a[:, 0]):+6.1f}%/yr  fall {np.median(a[:, 1]):6.1f}%  2025-26 {np.median(a[:, 2]):+6.1f}%/yr | "
              f"positive {(a[:, 0] > 0).sum()}/{len(a)} whole, {(a[:, 2] > 0).sum()}/{len(a)} 2025-26", flush=True)
    # 3. indices / commodities daily
    P = [(pd.Timestamp("2008-01-01"), "2008-26"), (pd.Timestamp("2015-01-01"), "2015-26"), (pd.Timestamp("2023-01-01"), "2023-26"), (pd.Timestamp("2025-01-01"), "2025-26")]
    for nm, t in (("Nifty", "^NSEI"), ("Bank Nifty", "^NSEBANK"), ("Sensex", "^BSESN"), ("S&P 500", "^GSPC"), ("Nasdaq 100", "^NDX"),
                  ("Gold", "GC=F"), ("Silver", "SI=F"), ("Crude", "CL=F")):
        d = yf.download(t, start="2006-01-01", progress=False, auto_adjust=False)
        d.columns = [x[0] if isinstance(x, tuple) else x for x in d.columns]; d = d[["Open", "High", "Low", "Close"]].dropna()
        d = d[(d.High >= d.Low) & (d.Low > 0)]
        show(f"{nm} daily", *(d[k].to_numpy(float) for k in ("Open", "High", "Low", "Close")), d.index, 0.0005, P)
    if os.environ.get("PILOT"):
        return
    # 4. NSE stocks daily
    fno = set(pd.read_csv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "data", "universe", "fno_stocks.csv")).Symbol)
    data = E.load(); rows = {g: [] for g in G4}; nf = sum(1 for s in data if s in fno)
    for s, x in data.items():
        o, h, l, c = (x[k].to_numpy(float) for k in "OHLC"); D = x.index; G = BW.gates(c)
        val = (x.C * x.V).rolling(20).mean().to_numpy(); ok = (val >= 1e8) & (D >= pd.Timestamp("2008-01-01"))
        for g in G4:
            gl, gs = G[g]
            gs2 = gs & ok if s in fno else np.zeros(len(c), bool)          # sells only on F&O stocks (futures)
            for (j, k, side, e, px, _) in BW.kal(o, h, l, c, gl & ok, gs2):
                rows[g].append((s, side, D[j], e, val[j - 1], D[k], side * (px / e - 1) - 0.002))
    print(f"R| ===== NSE stocks daily ({len(data)} loaded, sells only on the {nf} F&O stocks in today's list, >= Rs 10 cr/day, 0.2% cost; BUY books also as a 10-slot portfolio)", flush=True)
    for g in G4:
        T = pd.DataFrame(rows[g], columns=["sym", "side", "ed", "entry", "val", "xd", "ret"]); T["near"] = 0.0
        for sd, lab in ((1, "buys "), (-1, "sells F&O")):
            Z = T[T.side == sd]
            if not len(Z):
                continue
            z3 = Z[Z.ed >= "2023-01-01"]
            line = (f"R|   {g:5} {lab} | n {len(Z):6} won {(Z.ret > 0).mean() * 100:3.0f}% avg {Z.ret.mean() * 100:+5.2f}% median {Z.ret.median() * 100:+5.1f}% "
                    f"hold {(Z.xd - Z.ed).dt.days.median():.0f}d | 2023-26 n {len(z3)} avg {z3.ret.mean() * 100:+5.2f}%")
            if sd > 0:
                cells = []
                for a, lab2 in ((pd.Timestamp("2008-01-01"), "2008-26"), (pd.Timestamp("2015-01-01"), "2015-26"), (pd.Timestamp("2023-01-01"), "2023-26")):
                    E.START = a
                    cg, dd, nt = E.portfolio(Z[Z.ed >= a][["sym", "ed", "entry", "near", "val", "xd", "ret"]].reset_index(drop=True))
                    cells.append(f"{lab2} CAGR {cg:+5.1f}% fall {dd:6.1f}%")
                line += " | 10-slot: " + " | ".join(cells)
            print(line, flush=True)


if __name__ == "__main__":
    main()
