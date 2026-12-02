"""Momentum + Cup 9/21 run on different BASKETS of assets: stocks, ETFs, and mixes, India / US / Australia (2 Dec 2026, Amritpal:
"can a basket of ETF tested for same systems ... system should make a basket of such assets that triggers these two systems together,
we run them. There can be multiple permutations and combinations").

Systems = the live ones, unchanged (tools/research/tf921_long_base_test.py, mode 'live'): monthly all-time-high breakout above a rising
30-week SMA, liquid; base 12-23 months -> Cup 9/21 (close above all wicks, buy next day above that candle + 0.15%; exit daily EMA9 < EMA21);
base 24+ -> Momentum (daily close above the ATH-month high, buy next day above it + 0.15%; exit weekly close below the 30-week SMA).
Open trades marked at the last close.
Universes (Yahoo daily, adjusted):
  NSE stocks (app universe, >= Rs 2 cr/day)       India ETFs (funds.json IN etf, >= Rs 50 lakh/day)
  US stocks (app universe, >= $5 M/day)            US ETFs (funds.json US etf, >= $5 M/day)
  ASX stocks (app universe, >= A$1 M/day)          ASX ETFs (funds.json AU etf + Member Direct ETFs, >= A$200k/day)
Costs a round trip: NSE 0.4%, India ETF 0.2%, US 0.1%, ASX 0.2%.
Basket = the systems' trades from those universes sharing ONE 10-slot pool, 10% of equity a trade (ath_confirm_test.port), each trade's
return in its own currency (FX not modelled). Periods: last 2 years, 2021+, 2010+. Benchmarks: Nifty 50, S&P 500, ASX 200 (price).
Prints R| lines."""
import os
import sys
import time

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402
from global_universe import symbols  # noqa: E402
import json  # noqa: E402

TL.KEEP_OPEN = True


def load(tick, suffix=""):
    out = {}
    for i in range(0, len(tick), 150):
        ch = tick[i:i + 150]; d = None
        for _ in range(3):
            try:
                d = yf.download(ch, start="2005-01-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
            except Exception as e:  # noqa: BLE001
                print("retry", e); time.sleep(20)
        if d is None or d.empty:
            continue
        for t in ch:
            try:
                x = pd.DataFrame({"O": d["Open"][t], "H": d["High"][t], "L": d["Low"][t], "C": d["Close"][t], "V": d["Volume"][t]}).dropna()
            except Exception:  # noqa: BLE001
                continue
            x = x[(x.C > 0) & (x.O > 0)]
            r = x.C.pct_change().abs()
            if len(x) < 400 or (r > 0.6).any():            # too short, or a split / unit glitch
                continue
            x.index = pd.to_datetime(x.index).tz_localize(None); out[t] = x
    return out


def regime(bench):
    s = yf.download(bench, start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    return (s > s.rolling(200).mean()).to_dict(), s


def trades(P, reg, minv, cost, tag):
    TL.MINV, TL.COST = minv, cost
    T = []
    for s, x in P.items():
        try:
            T += TL.trades_for(s, x, reg, "live")
        except Exception as ex:  # noqa: BLE001
            print("err", s, ex)
    T = pd.DataFrame(T)
    if T.empty:
        return T
    T = T[((T.sys == "tf") & (T.v == "B")) | ((T.sys == "mom") & (T.v == "C"))].copy()
    T["u"] = tag
    print(f"R| {tag}: {len(P)} loaded, {len(T)} trades ({(T.sys == 'mom').sum()} Momentum, {(T.sys == 'tf').sum()} 9/21)", flush=True)
    return T


def main():
    F = json.load(open("data/scan/funds.json"))["rows"]
    etf = lambda m: sorted({r["symbol"] for r in F if r.get("market") == m and r.get("kind") == "etf" and r.get("symbol")})  # noqa: E731
    md = pd.read_csv("data/universe/member_direct.csv", header=None, names=["code", "type", "name"]) if os.path.exists("data/universe/member_direct.csv") else None
    au_etf = sorted(set(etf("AU")) | (set(md[md.type.astype(str).str.lower() == "etf"].code) if md is not None else set()))
    R = {"NSE": regime("^NSEI"), "US": regime("^GSPC"), "ASX": regime("^AXJO")}
    U = {}
    U["NSE stocks"] = trades({k.replace(".NS", ""): v for k, v in load(list(symbols("NSE").ticker)).items()}, R["NSE"][0], 2e7, 0.004, "NSE stocks")
    U["India ETFs"] = trades(load([s + ".NS" for s in etf("IN")]), R["NSE"][0], 5e6, 0.002, "India ETFs")
    U["US stocks"] = trades(load(list(symbols("US").ticker)), R["US"][0], 5e6, 0.001, "US stocks")
    U["US ETFs"] = trades(load(etf("US")), R["US"][0], 5e6, 0.001, "US ETFs")
    U["ASX stocks"] = trades(load(list(symbols("ASX").ticker)), R["ASX"][0], 1e6, 0.002, "ASX stocks")
    U["ASX ETFs"] = trades(load([s + ".AX" for s in au_etf]), R["ASX"][0], 2e5, 0.002, "ASX ETFs")
    B = [[k] for k in U] + [
        ["NSE stocks", "India ETFs"], ["US stocks", "US ETFs"], ["ASX stocks", "ASX ETFs"],
        ["India ETFs", "US ETFs", "ASX ETFs"],
        ["NSE stocks", "US ETFs"], ["NSE stocks", "US stocks"], ["NSE stocks", "India ETFs", "US ETFs"],
        ["NSE stocks", "India ETFs", "US stocks", "US ETFs"],
        ["NSE stocks", "India ETFs", "US stocks", "US ETFs", "ASX stocks", "ASX ETFs"]]
    last = max(T.dx.max() for T in U.values() if len(T))
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2021-01-01"), "2021+"), (pd.Timestamp("2010-01-01"), "2010+")):
        yrs = (last - a).days / 365.25
        bm = " | ".join(f"{nm} {((s.iloc[-1] / s.asof(a)) ** (1 / yrs) - 1) * 100:+.1f}%" for nm, (_, s) in (("Nifty 50", R["NSE"]), ("S&P 500", R["US"]), ("ASX 200", R["ASX"])))
        print(f"R| ===== {lab} (entries from {a.date()}) | index a year: {bm}", flush=True)
        for b in B:
            X = pd.concat([U[k] for k in b if len(U[k])], ignore_index=True)
            X = X[X.d >= a]
            if len(X) < 5:
                print(f"R|   {' + '.join(b):60} | n {len(X)}", flush=True); continue
            cg, dd = AC.port(X)
            print(f"R|   {' + '.join(b):60} | {cg:+6.1f}%/yr worst fall {dd:6.1f}% | trades {len(X):4} avg {X.ret.mean() * 100:+5.1f}% "
                  f"win {(X.ret > 0).mean() * 100:3.0f}% | Momentum {(X.sys == 'mom').mean() * 100:3.0f}% of signals", flush=True)


if __name__ == "__main__":
    main()
