"""Do the app's cup breakouts work better after a Stage 2 run INTO the cup? (29 Nov 2026, Amritpal: "Were all cups in our app simulated
after a stage 2 run" -> no rule exists -> "Test it").
Trades = the live rules from ath_confirm_test.py (NSE, Yahoo from 2000, trades from 2007, >= Rs 2 cr/day, 0.4% cost):
  Momentum (base >= 24 months) = variant C (daily close above the ATH-month high, buy next day above that candle's high + 0.15%)
  Cup 9/21 (base 12-23 months)  = variant B (daily close above every earlier wick, then the same next-day buy)
Each trade is tagged at its ATH month (the cup's left lip = the month with the highest monthly close before the breakout):
  run12  : that month's close vs the LOWEST monthly close of the 12 months before it (how big the advance into the lip was)
  ret12  : that month's close vs the close 12 months earlier
  stage2 : on the lip month's last day: close > SMA50 > SMA150 > SMA200, SMA200 rising over 21 days, close >= 1.3 x 52-week low
Filters compared: all (current) / run12 >= 30%, 50%, 100% / stage2 / stage2 + run12 >= 30%, and the opposite (no stage 2).
Per trade (avg, win, 2021-26) and the 10-slot portfolio (ath_confirm_test.port). Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ath_confirm_test as A  # noqa: E402


def tag(x, T):
    c = x.C; mon = c.resample("ME").last()
    s50, s150, s200 = c.rolling(50).mean(), c.rolling(150).mean(), c.rolling(200).mean()
    lo52 = c.rolling(252).min()
    out = []
    for r in T:
        mp = pd.Timestamp(r["d"]).to_period("M") - int(r["base"])          # the lip month
        me = mp.to_timestamp(how="end").normalize()
        k = mon.index.searchsorted(me)
        if k >= len(mon) or k < 12:
            out.append(dict(r, run12=np.nan, ret12=np.nan, stage2=False)); continue
        lip = mon.iloc[k]
        run12 = lip / mon.iloc[k - 12:k].min() - 1
        ret12 = lip / mon.iloc[k - 12] - 1
        d = c.index[c.index <= mon.index[k]][-1]; i = c.index.get_loc(d)
        st2 = bool(c.iloc[i] > s50.iloc[i] > s150.iloc[i] > s200.iloc[i] and i >= 21 and s200.iloc[i] > s200.iloc[i - 21]
                   and c.iloc[i] >= 1.3 * lo52.iloc[i])
        out.append(dict(r, run12=run12, ret12=ret12, stage2=st2))
    return out


def main():
    print(f"R| market {A.MKT}, cost {A.COST * 100:.1f}%", flush=True)
    nif = yf.download(A.BENCH, start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = A.load(); T = []
    for s, x in P.items():
        try:
            tr = [t for t in A.trades_for(s, x, reg) if (t["sys"] == "mom" and t["v"] == "C") or (t["sys"] == "tf" and t["v"] == "B")]
            T += tag(x, tr)
        except Exception as e:  # noqa: BLE001
            print("err", s, e)
    T = pd.DataFrame(T); T = T[T.d >= "2007-01-01"]
    print(f"R| {len(P)} stocks, {len(T)} trades; median run into the lip: {T.run12.median() * 100:.0f}% (from the 12-month low), "
          f"{T.ret12.median() * 100:.0f}% (12-month return); Stage 2 at the lip: {T.stage2.mean() * 100:.0f}% of trades", flush=True)
    F = [("all (current rule)", lambda X: X), ("run12 >= 30%", lambda X: X[X.run12 >= 0.30]), ("run12 >= 50%", lambda X: X[X.run12 >= 0.50]),
         ("run12 >= 100%", lambda X: X[X.run12 >= 1.00]), ("run12 < 30% (opposite)", lambda X: X[X.run12 < 0.30]),
         ("Stage 2 at the lip", lambda X: X[X.stage2]), ("NOT Stage 2 (opposite)", lambda X: X[~X.stage2]),
         ("Stage 2 + run12 >= 30%", lambda X: X[X.stage2 & (X.run12 >= 0.30)]), ("ret12 >= 30%", lambda X: X[X.ret12 >= 0.30])]
    for sysk, lab in (("mom", "MOMENTUM (base 24+ m, close confirm)"), ("tf", "CUP 9/21 (base 12-23 m, close above wicks)")):
        print(f"R| ===== {lab} =====", flush=True)
        S = T[T.sys == sysk]
        for nm, f in F:
            X = f(S)
            if len(X) < 15:
                print(f"R| {nm:26s} n {len(X)}", flush=True); continue
            xb = X[X.d >= "2021-01-01"]; cg, dd = A.port(X)
            print(f"R| {nm:26s} n {len(X):5d} | win {(X.ret > 0).mean() * 100:3.0f}% | avg {X.ret.mean() * 100:+6.2f}% | median {X.ret.median() * 100:+5.1f}% | "
                  f"2021-26 avg {xb.ret.mean() * 100:+6.2f}% (n {len(xb)}) | 10-slot CAGR {cg:+5.1f}% maxDD {dd:6.1f}%", flush=True)
        q = S.dropna(subset=["run12"]).copy(); q["b"] = pd.qcut(q.run12, 5, duplicates="drop")
        print("R| by run into the lip (quintiles): " + " | ".join(f"{str(k)}: n {len(g)} avg {g.ret.mean() * 100:+.1f}% win {(g.ret > 0).mean() * 100:.0f}%"
                                                                  for k, g in q.groupby("b", observed=True)), flush=True)


if __name__ == "__main__":
    main()
