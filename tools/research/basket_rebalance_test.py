"""Inside a basket trade: swap a stock only when THAT stock exits, instead of re-picking every month (2 Dec 2026, Amritpal on the +427%
Nifty AI Catalysts basket: "Rebalance should be on exit bases if a stock, is that version tested").

Baskets: the 5 strongest stocks (6-month return, liquid >= Rs 2 cr/day) per Nifty theme / NSE industry (claude/small-industry-theme-
baskets-test.md). Entry signals are unchanged: the live systems on the monthly re-picked basket line (Momentum base 24+, Cup 9/21 12-23).
From each entry the basket is held four ways, each with its own value line, and the trade ends on the basket exit rule applied to THAT
line (Momentum: weekly close below the 30-week SMA; Cup 9/21: daily close with EMA 9 < EMA 21; sold next close):
  M  monthly   : re-pick the 5 strongest at every month-end (the tested version)
  W  weekly-SMA: keep a stock until its own weekly close < its 30-week SMA, then swap in the strongest theme stock not held (next close)
  E  EMA 9/21  : keep a stock until its own daily EMA 9 < EMA 21, then swap
  H  hold      : keep the 5 bought at entry, no swaps
0.2% a side on every buy / sell (0.4% round trip). Pool of 5 slots (20% each). Periods: last 2 years, 2019+, 2010+. Prints R| lines."""
import json
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402
from rule_baskets_test import port  # noqa: E402

TL.KEEP_OPEN = True; TL.MINV, TL.COST = 0, 0.004
SIDE = 0.002


def main():
    nif = yf.download("^NSEI", start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load()
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(C.index)
    C = C[C.index >= "2006-01-01"]; V = V.reindex(C.index)
    LQ = ((C * V).rolling(60, min_periods=40).median() >= 2e7).fillna(False)
    R1 = (C / C.shift(1) - 1).clip(-0.2, 0.2).fillna(0); LK = C / C.shift(126) - 1
    E9, E21 = C.ewm(span=9, adjust=False).mean(), C.ewm(span=21, adjust=False).mean()
    EXE = (E9 < E21)                                                     # stock-level 9/21 exit state (daily)
    W = C.resample("W-FRI").last(); S30 = W.rolling(30).mean()
    EXW = (W < S30).reindex(C.index, method="ffill").fillna(False)       # stock-level weekly-close-below-SMA30 state
    me = list(C.groupby(C.index.to_period("M")).tail(1).index); mes = set(me)
    idx = C.index; pos = {d: i for i, d in enumerate(idx)}
    G = json.load(open("data/scan/group_pulse.json"))
    GR = {("ind", r["basic"]): [m["symbol"] for m in r["members"] if m["symbol"] in C.columns] for r in G["nse"]["rows"]}
    th = pd.read_csv("data/universe/themes.csv")
    GR.update({("theme", k): [s for s in g.Symbol if s in C.columns] for k, g in th.groupby("Theme")})
    GR = {k: v for k, v in GR.items() if len(v) >= 6}

    def strongest(cols, d, n, excl=()):
        k = LK.loc[d, cols][LQ.loc[d, cols]].dropna().drop(list(excl), errors="ignore")
        return list(k.sort_values(ascending=False).head(n).index)

    WKLAST = set(idx.to_series().groupby(idx.to_period("W-FRI")).max())

    def hold(cols, d0, sysk, mode):
        """value line from the entry close d0 (buy the 5 strongest) until the basket exit on its own line"""
        held = strongest(cols, d0, 5)
        if len(held) < 5:
            return None
        v = 1.0 - SIDE; w = {s: v / 5 for s in held}; i = pos[d0]; swaps = 0; ncash = 0
        e9 = e21 = v; k9, k21 = 2 / 10, 2 / 22; n = 0; wk = []
        while i + 1 < len(idx):
            i += 1; d = idx[i]; n += 1
            for s in list(w):
                if not s.startswith("CASH"):
                    w[s] *= 1 + R1.at[d, s]
            v = sum(w.values()); e9 += k9 * (v - e9); e21 += k21 * (v - e21)
            if sysk == "tf":
                if n > 21 and e9 < e21:
                    break
            elif d in WKLAST:
                wk.append(v)
                if len(wk) >= 30 and v < sum(wk[-30:]) / 30:
                    break
            out, ins = [], []
            if mode == "M" and d in mes:
                new = strongest(cols, d, 5)
                if len(new) == 5:
                    out = [s for s in w if s not in new]; ins = [s for s in new if s not in w]
            elif mode in ("W", "E"):
                ex = EXW if mode == "W" else EXE
                out = [s for s in w if not s.startswith("CASH") and bool(ex.at[d, s])]
                if out:
                    cand = strongest(cols, d, 10, excl=[s for s in w if not s.startswith("CASH")])
                    ins = [s for s in cand if not bool(ex.at[d, s])][:len(out)]
                cash = [s for s in w if s.startswith("CASH")]
                if cash and not out:                               # put idle cash back to work when a candidate appears
                    cand = strongest(cols, d, 10, excl=[s for s in w if not s.startswith("CASH")])
                    cand = [s for s in cand if not bool(ex.at[d, s])][:len(cash)]
                    for c_, s in zip(cash, cand):
                        w[s] = w.pop(c_) * (1 - SIDE); swaps += 1
            for k_, s in enumerate(out):
                val = w.pop(s) * (1 - SIDE); swaps += 1
                if k_ < len(ins):
                    w[ins[k_]] = val * (1 - SIDE)
                else:
                    ncash += 1; w["CASH%d" % ncash] = val
        ret = v * (1 - SIDE) - 1
        return dict(d=d0, dx=idx[i], ret=ret, open=i + 1 >= len(idx), swaps=swaps)

    res = {m: [] for m in "MWEH"}
    for (kind, g), cols in GR.items():
        if kind != "theme":
            continue
        ret = pd.Series(0.0, index=idx); prev = set(); first = None
        for i, d in enumerate(me[:-1]):
            pick = strongest(cols, d, 5)
            if len(pick) < 5:
                continue
            seg = (idx > d) & (idx <= me[i + 1]); fd = idx[seg]
            ret[seg] = R1.loc[seg, pick].mean(axis=1)
            if len(fd):
                ret[fd[0]] -= 0.004 * (1.0 if not prev else len(set(pick) - prev) / len(pick)); first = first or fd[0]
            prev = set(pick)
        if first is None:
            continue
        lv = 100 * (1 + ret[ret.index >= first]).cumprod()
        x = pd.DataFrame({"O": lv, "H": lv, "L": lv, "C": lv, "V": 1e12})
        if len(x) < 400:
            continue
        T = [t for t in TL.trades_for(g, x, reg, "live") if (t["sys"] == "tf" and t["v"] == "B") or (t["sys"] == "mom" and t["v"] == "C")]
        for t in T:
            d0 = idx[idx.searchsorted(t["d"]) - 1] if idx.searchsorted(t["d"]) > 0 else t["d"]
            for m in "MWEH":
                h = hold(cols, d0, t["sys"], m)
                if h:
                    res[m].append(dict(sym=g, sys=t["sys"], **h))
        print(f"R| {g}: {len(T)} entries", flush=True)
    last = idx[-1]
    NM = dict(M="monthly re-pick (tested)", W="swap on stock's weekly close < 30-wk SMA", E="swap on stock's EMA 9 < 21", H="no swaps (hold the 5)")
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2019-01-01"), "2019+"), (pd.Timestamp("2010-01-01"), "2010+")):
        print(f"R| ===== theme 5-strongest baskets, {lab}", flush=True)
        for m in "MWEH":
            X = pd.DataFrame(res[m]); X = X[X.d >= a] if len(X) else X
            if len(X) < 3:
                print(f"R|   {NM[m]:42} n {len(X)}", flush=True); continue
            c5, d5 = port(X, 5)
            print(f"R|   {NM[m]:42} | n {len(X)} avg {X.ret.mean() * 100:+6.1f}% median {X.ret.median() * 100:+5.1f}% win {(X.ret > 0).mean() * 100:3.0f}% "
                  f"swaps/trade {X.swaps.mean():4.1f} | 5 slots {c5:+6.1f}%/yr worst fall {d5:6.1f}%", flush=True)
    X = pd.DataFrame(res["M"]).sort_values("ret", ascending=False).head(5)
    for r in X.itertuples():
        w_ = [x for x in res["W"] if x["sym"] == r.sym and x["d"] == r.d]; e_ = [x for x in res["E"] if x["sym"] == r.sym and x["d"] == r.d]
        h_ = [x for x in res["H"] if x["sym"] == r.sym and x["d"] == r.d]
        print(f"R| top trade {r.sym} {r.d.date()}: monthly {r.ret * 100:+.0f}% | weekly-SMA swap {w_[0]['ret'] * 100 if w_ else float('nan'):+.0f}% | "
              f"EMA swap {e_[0]['ret'] * 100 if e_ else float('nan'):+.0f}% | hold {h_[0]['ret'] * 100 if h_ else float('nan'):+.0f}%", flush=True)


if __name__ == "__main__":
    main()
