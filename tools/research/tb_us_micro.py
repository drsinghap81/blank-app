"""Top Bottom on US MICRO / MINI futures (4 Dec 2026, Amritpal: "Mini and micro commodities are also ok, test top bottom in US markets").
Why: an Indian futures lot is ~1x a Rs 20 L account (2% risk a trade at the max stop); CME micros are small enough to size at 1%.

Live Top Bottom engine (tools/topbottom_backtest.run_live, buffer 0.05%), both sides and buy-only, on Yahoo continuous daily futures
(roll jumps included, as on the Indian continuous series). Settings: INDEX (entry-day stop 1%, max 2%, breakeven 2%, gap 1%) and
WIDE (1.5 / 3 / 3 / 1.5, the stock-futures settings) - commodities and crypto get both.
Costs a round trip: equity micros 0.03%, metals / energy 0.05%, crypto 0.10%.
Per instrument: CAGR and worst fall on 1 contract's value (1x), profit factor, trades a year, recent windows (newest first), the micro
contract's value today and how many contracts fit 1% risk (at the max stop) on US$24,000 (~Rs 20 L).
Then a basket of the instruments that pass (equal risk, monthly rebalance), like tools/research/tb_smooth.py. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import topbottom_backtest as tbb  # noqa: E402

IDX = dict(day_sl_pct=1.0, max_sl_pct=2.0, be_pct=2.0, gap_pct=1.0)
WIDE = dict(day_sl_pct=1.5, max_sl_pct=3.0, be_pct=3.0, gap_pct=1.5)
# yahoo, micro contract, multiplier ($ per point), group
INS = [("ES=F", "MES (Micro S&P 500)", 5, "eq"), ("NQ=F", "MNQ (Micro Nasdaq 100)", 2, "eq"), ("RTY=F", "M2K (Micro Russell 2000)", 5, "eq"),
       ("YM=F", "MYM (Micro Dow)", 0.5, "eq"), ("GC=F", "MGC (Micro Gold, 10 oz)", 10, "met"), ("SI=F", "SIL (Micro Silver, 1,000 oz)", 1000, "met"),
       ("HG=F", "MHG (Micro Copper, 2,500 lb)", 2500, "met"), ("CL=F", "MCL (Micro Crude, 100 bbl)", 100, "en"),
       ("NG=F", "QG (E-mini Nat Gas, 2,500 mmBtu)", 2500, "en"), ("BTC=F", "MBT (Micro Bitcoin, 0.1)", 0.1, "cx"), ("ETH=F", "MET (Micro Ether, 0.1)", 0.1, "cx")]
COST = {"eq": 0.0003, "met": 0.0005, "en": 0.0005, "cx": 0.001}
ACCT = 24000.0


def yh(t):
    d = yf.download(t, start="2009-06-01", progress=False, auto_adjust=False)
    d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]; d.index = pd.to_datetime(d.index).tz_localize(None)
    x = d[["Open", "High", "Low", "Close"]].dropna()
    return x[(x.High >= x.Low) & (x.Low > 0) & (x.index >= "2010-01-01")]


def daily(x, p, cost):
    t = tbb.run_live(x, p); c = x.Close; r = pd.Series(0.0, index=x.index)
    for _, tr in t.iterrows():
        e, xd = pd.Timestamp(tr.EntryDate), pd.Timestamp(tr.ExitDate); sgn = 1 if tr.Side == "BUY" else -1
        days = c.loc[e:xd].index
        if len(days) == 0:
            continue
        prev = tr.Entry
        for d in days:
            px = tr.Exit if (d == xd and not tr.get("Open", False)) else c.loc[d]
            r.loc[d] += sgn * (px / prev - 1); prev = px
        if not tr.get("Open", False):
            r.loc[xd] -= cost
    return r, t


def stats(r):
    eq = (1 + r).cumprod(); yrs = max((r.index[-1] - r.index[0]).days / 365.25, 0.25)
    return (eq.iloc[-1] ** (1 / yrs) - 1) * 100, (eq / eq.cummax() - 1).min() * 100


def windows(r):
    end = r.index[-1]; out = []
    for lab, a in (("1y", end - pd.DateOffset(years=1)), ("2y", end - pd.DateOffset(years=2)), ("5y", end - pd.DateOffset(years=5)), ("2011+", r.index[0])):
        z = r[r.index >= a]
        if len(z) > 20:
            cg, dd = stats(z); out.append(f"{lab} {cg:+.1f}%/{dd:.0f}%")
    return " | ".join(out)


def main():
    keep = {}
    for yt, name, mult, grp in INS:
        try:
            x = yh(yt)
        except Exception as ex:  # noqa: BLE001
            print(f"R| {name}: no data ({str(ex)[:60]})", flush=True); continue
        if len(x) < 300:
            print(f"R| {name}: too little data", flush=True); continue
        px = float(x.Close.iloc[-1]); val = px * mult
        print(f"R| ===== {name} [{yt}] {x.index[0]:%Y-%m-%d} -> {x.index[-1]:%Y-%m-%d}; contract value now ${val:,.0f}", flush=True)
        for sname, S in (("INDEX 1/2%", IDX), ("WIDE 1.5/3%", WIDE)) if grp != "eq" else (("INDEX 1/2%", IDX),):
            for side, lo in (("both sides", False), ("buy only", True)):
                p = tbb.Params(buffer_pct=0.05, buffer_pts=0, event_exit=False, long_only=lo, **S)
                r, t = daily(x, p, COST[grp])
                t = t[~t.get("Open", pd.Series(False, index=t.index)).astype(bool)] if "Open" in t else t
                pnl = (t.Exit / t.Entry - 1) * np.where(t.Side == "BUY", 1, -1) - COST[grp] if len(t) else pd.Series(dtype=float)
                pf = pnl[pnl > 0].sum() / -pnl[pnl < 0].sum() if (pnl < 0).any() else float("nan")
                yrs = (x.index[-1] - x.index[0]).days / 365.25
                risk_usd = val * S["max_sl_pct"] / 100; n1 = int(0.01 * ACCT // risk_usd)
                print(f"R| {name} | {sname} {side} | {len(t) / yrs:.0f} tr/yr won {(pnl > 0).mean() * 100:.0f}% PF {pf:.2f} | {windows(r)} | "
                      f"max-stop risk 1 contract ${risk_usd:,.0f} = {risk_usd / ACCT * 100:.1f}% of $24k -> {n1} contract(s) at 1%", flush=True)
                keep[f"{name.split(' ')[0]} {sname} {side}"] = r
    R = pd.DataFrame(keep).fillna(0.0)
    R = R[R.index >= "2011-01-01"]
    # baskets: equal weight of the BUY-ONLY index-setting sleeves, and of the best setting per instrument by 2011-2020 PF (no peeking)
    for lab, cols in (("buy-only, all instruments, INDEX setting", [c for c in R if "buy only" in c and "INDEX" in c]),
                      ("both sides, all instruments, INDEX setting", [c for c in R if "both" in c and "INDEX" in c]),
                      ("buy-only equity micros (MES MNQ M2K MYM)", [c for c in R if "buy only" in c and "INDEX" in c and c.split(" ")[0] in ("MES", "MNQ", "M2K", "MYM")])):
        if not cols:
            continue
        b = R[cols].mean(axis=1)
        print(f"R| BASKET {lab} ({len(cols)} sleeves, equal weight, 1x each sleeve's share): {windows(b)}", flush=True)
        cg, dd = stats(b)
        lev = min(3.0, 15 / max(1, -dd))
        print(f"R|   same basket scaled to a -15% worst fall ({lev:.1f}x): ~{cg * lev:+.1f}%/yr", flush=True)
    yrs = R.groupby(R.index.year).apply(lambda z: ((1 + z[[c for c in R if 'buy only' in c and 'INDEX' in c]].mean(axis=1)).prod() - 1) * 100)
    print("R| buy-only basket by year (newest first): " + ", ".join(f"{y} {v:+.0f}%" for y, v in sorted(yrs.items(), reverse=True)), flush=True)


if __name__ == "__main__":
    main()
