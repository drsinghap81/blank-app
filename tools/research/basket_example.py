"""Example basket charts (2 Dec 2026, Amritpal: "Show an example basket chart with markers ath monthly cup and 9/21").
Theme baskets of the 5 strongest stocks (6-month return, re-picked monthly; tools/research/small_baskets_test.py), run through the live
systems. Prints, as R|EX JSON lines, the basket line around (a) the biggest Momentum trade and (b) the biggest Cup 9/21 trade, with the
ATH month, trigger, base, entry / exit and the members at entry - for drawing the chart elsewhere."""
import json
import os
import sys

import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402

TL.KEEP_OPEN = True; TL.MINV, TL.COST = 0, 0.004


def main():
    nif = yf.download("^NSEI", start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load()
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(C.index)
    C = C[C.index >= "2006-01-01"]; V = V.reindex(C.index)
    LQ = ((C * V).rolling(60, min_periods=40).median() >= 2e7).fillna(False)
    R1 = (C / C.shift(1) - 1).clip(-0.2, 0.2); LK = C / C.shift(126) - 1
    me = list(C.groupby(C.index.to_period("M")).tail(1).index)
    th = pd.read_csv("data/universe/themes.csv"); TH = {k: [s for s in g.Symbol if s in C.columns] for k, g in th.groupby("Theme")}
    best = {}
    for g, cols in TH.items():
        if len(cols) < 6:
            continue
        ret = pd.Series(0.0, index=C.index); prev = set(); first = None; picks = {}
        for i, d in enumerate(me[:-1]):
            key = LK.loc[d, cols][LQ.loc[d, cols]].dropna()
            pick = list(key.sort_values(ascending=False).head(5).index)
            if len(pick) < 5:
                continue
            seg = (C.index > d) & (C.index <= me[i + 1]); fd = C.index[seg]
            ret[seg] = R1.loc[seg, pick].mean(axis=1).fillna(0)
            if len(fd):
                ret[fd[0]] -= 0.004 * (1.0 if not prev else len(set(pick) - prev) / len(pick)); first = first or fd[0]; picks[fd[0]] = pick
            prev = set(pick)
        if first is None:
            continue
        lv = 100 * (1 + ret[ret.index >= first]).cumprod()
        x = pd.DataFrame({"O": lv, "H": lv, "L": lv, "C": lv, "V": 1e12})
        if len(x) < 400:
            continue
        for t in TL.trades_for(g, x, reg, "live"):
            if not ((t["sys"] == "tf" and t["v"] == "B") or (t["sys"] == "mom" and t["v"] == "C")):
                continue
            if t["sys"] not in best or t["ret"] > best[t["sys"]][0]["ret"]:
                best[t["sys"]] = (t, lv, picks)
    for sk, (t, lv, picks) in best.items():
        d = t["d"]; mon = lv.resample("ME").agg(["max", "last"])
        past = mon[mon.index < pd.Timestamp(d.year, d.month, 1)]; am = past["last"].idxmax()
        a = am - pd.DateOffset(months=8); b = (t["dx"] if not t["open"] else lv.index[-1]) + pd.DateOffset(months=4)
        seg = lv[(lv.index >= a) & (lv.index <= b)]
        mem = picks[max(p for p in picks if p <= d)]
        print("R|EX " + json.dumps(dict(sys=sk, theme=t["sym"], d=str(d.date()), dx=str(t["dx"].date()), open=bool(t["open"]), ret=round(t["ret"] * 100, 1),
                                         base=int(t["base"]), ath_month=str(am.date())[:7], ath_close=round(float(past.loc[am, "last"]), 2),
                                         trigger=round(float(past.loc[am, "max"]), 2), members=mem,
                                         t=[str(z.date()) for z in seg.index], c=[round(float(v), 2) for v in seg.values])), flush=True)


if __name__ == "__main__":
    main()
