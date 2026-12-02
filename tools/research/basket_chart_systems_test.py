"""Run Momentum + Cup 9/21 on the CHART OF A WHOLE BASKET (2 Dec 2026, Amritpal: "that basket of stocks or etf or mf as whole qualify
for both systems. I mean you add say 20 stocks and then that chart of basket obeys these two rules together").

Each basket is turned into one price line, the systems are run on that line exactly as on a stock (tf921_long_base_test.trades_for,
'live' route: base 12-23 months -> Cup 9/21, 24+ -> Momentum, above a rising 30-week SMA), and a signal buys the WHOLE basket
(one slot, 10% of equity, 0.4% round trip). Baskets:
  industries : NSE basic industries (group_pulse.json, today's members - survivorship), equal weight of the liquid members
               (>= Rs 2 cr/day, daily returns clipped +/-20%), >= 4 liquid members; the line's high/low = its close.
  indices    : the 28 NSE sector / thematic indices in index_ohlcv.csv.gz (real OHLC, from 2016).
  top20      : 'Nifty-like' baskets of the 20 most-traded stocks of each NSE sector (sector_weights.nse_members) - one per sector.
Compared with the live stock systems on the same span and with holding every industry equally. 10-slot pool (ath_confirm_test.port).
Periods: last 2 years, 2021+, 2017+. Prints R| lines."""
import json
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402
from sector_weights import nse_members  # noqa: E402

TL.KEEP_OPEN = True


def line_df(s, start):
    s = s[s.index >= start].dropna()
    return pd.DataFrame({"O": s, "H": s, "L": s, "C": s, "V": 1e12})


def run(lines, reg, tag):
    TL.MINV, TL.COST = 0, 0.004
    T = []
    for k, x in lines.items():
        if len(x) < 400:
            continue
        try:
            T += TL.trades_for(k, x, reg, "live")
        except Exception as ex:  # noqa: BLE001
            print("err", k, ex)
    T = pd.DataFrame(T)
    if T.empty:
        return T
    T = T[((T.sys == "tf") & (T.v == "B")) | ((T.sys == "mom") & (T.v == "C"))].copy(); T["u"] = tag
    print(f"R| {tag}: {len(lines)} baskets, {len(T)} signals ({(T.sys == 'mom').sum()} Momentum, {(T.sys == 'tf').sum()} 9/21)", flush=True)
    return T


def main():
    nif = yf.download("^NSEI", start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load()
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(C.index)
    C = C[C.index >= "2009-01-01"]; V = V.reindex(C.index)
    liq = ((C * V).rolling(60, min_periods=40).median() >= 2e7).shift(1, fill_value=False)
    R1 = (C / C.shift(1) - 1).clip(-0.2, 0.2)

    def basket(cols, need=4):
        cols = [c for c in cols if c in C.columns]
        if len(cols) < need:
            return None
        lq = liq[cols]; r = R1[cols].where(lq).mean(axis=1)
        ok = lq.sum(axis=1) >= need
        return (1 + r.where(ok).fillna(0)).cumprod().where(ok.cummax())
    G = json.load(open("data/scan/group_pulse.json"))
    IND = {r["basic"]: basket([m["symbol"] for m in r["members"]]) for r in G["nse"]["rows"]}
    IND = {k: line_df(v, "2009-01-01") for k, v in IND.items() if v is not None}
    I = pd.read_csv("data/scan/index_ohlcv.csv.gz", parse_dates=["Date"])
    IDX = {}
    for k, g in I.groupby("INDEX"):
        g = g.set_index("Date").sort_index()
        IDX[k] = pd.DataFrame({"O": g.Open, "H": g.High, "L": g.Low, "C": g.Close, "V": 1e12}).dropna()
    M, mc, _u = nse_members()
    TOP = {}
    for nm, mem in M.items():
        mem = [s for s in mem if s in C.columns]
        top = sorted(mem, key=lambda s: -float(np.nan_to_num((C[s] * V[s]).tail(250).median())))[:20]
        b = basket(top, 8)
        if b is not None:
            TOP["top20 " + nm] = line_df(b, "2009-01-01")
    U = {"industries": run(IND, reg, "industries"), "indices": run(IDX, reg, "indices"), "top20": run(TOP, reg, "top20 sector baskets")}
    # the live stock systems on the same data, for comparison
    TL.MINV, TL.COST = 2e7, 0.004
    S = []
    for s, x in P.items():
        try:
            S += TL.trades_for(s, x, reg, "live")
        except Exception:  # noqa: BLE001
            pass
    S = pd.DataFrame(S); S = S[((S.sys == "tf") & (S.v == "B")) | ((S.sys == "mom") & (S.v == "C"))]
    U["stocks (live)"] = S
    allind = pd.DataFrame({k: v.C for k, v in IND.items()}).pct_change().mean(axis=1).fillna(0)
    last = max(T.dx.max() for T in U.values() if len(T))
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2021-01-01"), "2021+"), (pd.Timestamp("2017-01-01"), "2017+")):
        yrs = (last - a).days / 365.25
        hold = (1 + allind[allind.index >= a]).prod() ** (1 / yrs) - 1
        nf = (nif.iloc[-1] / nif.asof(a)) ** (1 / yrs) - 1
        print(f"R| ===== {lab}: Nifty 50 {nf * 100:+.1f}%/yr | hold every industry equally {hold * 100:+.1f}%/yr", flush=True)
        for nm, combo in (("industries", ["industries"]), ("indices", ["indices"]), ("top20 sector baskets", ["top20"]),
                          ("industries + indices + top20", ["industries", "indices", "top20"]), ("stocks (live)", ["stocks (live)"]),
                          ("stocks + industry baskets", ["stocks (live)", "industries"])):
            X = pd.concat([U[k] for k in combo if len(U[k])], ignore_index=True); X = X[X.d >= a]
            if len(X) < 5:
                print(f"R|   {nm:32} n {len(X)}", flush=True); continue
            cg, dd = AC.port(X)
            print(f"R|   {nm:32} | {cg:+6.1f}%/yr worst fall {dd:6.1f}% | signals {len(X):4} avg {X.ret.mean() * 100:+5.1f}% win {(X.ret > 0).mean() * 100:3.0f}% "
                  f"hold {X.hold.median():.0f}d | Momentum {(X.sys == 'mom').mean() * 100:3.0f}%", flush=True)
    live = {k: v for k, v in U.items() if k != "stocks (live)"}
    for k, T in live.items():
        if len(T):
            o = T[T.open].sort_values("d")
            if len(o):
                print(f"R| open now ({k}): " + ", ".join(f"{r.sym} {r.sys} since {r.d.date()} {r.ret * 100:+.1f}%" for r in o.itertuples()), flush=True)


if __name__ == "__main__":
    main()
