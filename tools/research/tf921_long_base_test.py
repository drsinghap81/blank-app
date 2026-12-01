"""Cup 9/21 (EMA 9/21 exit) on bases LONGER than 23 months too (2 Dec 2026, Amritpal: "why you checks 9/21 on 12-23 months, test it for
highers too").

Same setups as the live app (tools/research/ath_confirm_test.py): monthly ATH breakouts, base >= 12 months, above a rising 30-week SMA,
liquid; full NSE, 0.4% costs. Live entries: Momentum = C (daily close above the ATH-month high, buy next day above that candle + 0.15%),
Cup 9/21 = B (close above all wicks, next day + 0.15%).
Routes compared on the SAME breakouts:
  live    : base 12-23 -> 9/21 (entry B, exit EMA9 < EMA21), base 24+ -> Momentum (entry C, exit weekly close < 30-week SMA)
  tf_all  : every base -> 9/21 rules (entry B, EMA exit)        mom_all : every base -> Momentum rules (entry C, weekly SMA30 exit)
Per trade and as a 10-slot portfolio (ath_confirm_test.port), split by base 12-23 / 24-35 / 36+; periods last 2 years, 2021+, 2007+.
Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
from ath_confirm_test import BUF  # noqa: E402,F401

AC.KEEP_OPEN = True
KEEP_OPEN = True
COST = AC.COST
MINV = AC.MINV


def trades_for(sym, x, reg, mode):
    o, h, l, c = (x[k].to_numpy(float) for k in "OHLC"); D = x.index; n = len(c)
    val = (x.C * x.V).rolling(20).mean().to_numpy(float)
    e9 = x.C.ewm(span=9, adjust=False).mean().to_numpy(float); e21 = x.C.ewm(span=21, adjust=False).mean().to_numpy(float)
    wk = x.C.resample("W-FRI").last().dropna(); s30 = wk.rolling(30).mean()
    wk_ok = (wk > s30) & (s30 > s30.shift(4))
    wk_below = wk < s30
    # map each day to the last COMPLETED week (strictly before this day's week)
    wk_idx = np.searchsorted(wk.index.values, D.values, side="left") - 1
    mon = x.resample("ME").agg({"H": "max", "C": "last"}).dropna()
    m_of_day = np.searchsorted(mon.index.values, D.values, side="left")        # index of this day's month in mon
    cumh = np.maximum.accumulate(h)
    out = []
    # monthly state: for month k (current, incomplete), ATH month = argmax close over months < k
    mc = mon.C.to_numpy(float); mh = mon.H.to_numpy(float)
    best = np.full(len(mon), -1)
    bi = -1
    for k in range(len(mon)):
        best[k] = bi
        if bi < 0 or mc[k] > mc[bi]:
            bi = k

    def exit_after(j, sysk):
        """index of the exit fill (next open) and price"""
        if sysk == "tf":
            for k in range(j + 1, n - 1):
                if e9[k] < e21[k]:
                    return k + 1, o[k + 1]
        else:
            for k in range(j + 1, n):
                w = wk_idx[k]
                if w > wk_idx[k - 1] and w >= 0 and wk.index[w] > D[j] and bool(wk_below.iloc[w]):   # a week just completed below SMA30
                    return k, o[k]
        return None

    done = {}                      # (variant, ath month) -> traded
    pend = {}                      # variant -> (buy level, last day index allowed, ath month, sys)
    for j in range(260, n - 2):
        mk = m_of_day[j]
        if mk >= len(mon):
            continue
        am = best[mk]
        if am < 0:
            continue
        base = mk - am
        w = wk_idx[j]
        if w < 30 or not bool(wk_ok.iloc[w]) or not (val[j] >= MINV) or base < 12:
            pend.clear(); continue
        sysk = {"live": "tf" if base < 24 else "mom", "tf_all": "tf", "mom_all": "mom"}[mode]
        trig = mh[am]
        wick = cumh[j - 1]          # every intraday high before today
        fills = []
        # A: intraday cross of the ATH-month high
        if ("A", am) not in done and h[j] > trig:
            fills.append(("A", j, max(o[j], trig)))
        # pending next-day buy-stops (C, B, B5)
        for v in list(pend):
            lvl, last, am0, s0 = pend[v]
            if am0 != am or j > last:
                del pend[v]; continue
            if h[j] > lvl:
                fills.append((v, j, max(o[j], lvl))); del pend[v]
        for v, jj, px in fills:
            done[(v, am)] = True
            ex = exit_after(jj, sysk)
            if ex is None:
                if not KEEP_OPEN:
                    continue
                ex = (n - 1, c[n - 1])            # 26 Nov 2026 (combo_compare): still open -> marked at the last close
            k, xp = ex
            out.append(dict(sym=sym, v=v, sys=sysk, d=D[jj], dx=D[k], ret=xp / px - 1 - COST, hold=k - jj, bull=bool(reg.get(D[jj], True)), base=base, mode=mode,
                            e=float(px), x=float(xp), open=ex[0] == n - 1 and KEEP_OPEN))
        # set up next-day orders from today's close
        if ("C", am) not in done and "C" not in pend and c[j] > trig:
            pend["C"] = (h[j] * (1 + BUF), j + 1, am, sysk)
        if c[j] > max(wick, trig):
            if ("B", am) not in done and "B" not in pend:
                pend["B"] = (h[j] * (1 + BUF), j + 1, am, sysk)
            if ("B5", am) not in done and "B5" not in pend:
                pend["B5"] = (h[j] * (1 + BUF), j + 5, am, sysk)
    return out




def main():
    nif = yf.download(AC.BENCH, start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load(); T = []
    for s, x in P.items():
        for mode in ("live", "tf_all", "mom_all"):
            try:
                T += trades_for(s, x, reg, mode)
            except Exception as ex:  # noqa: BLE001
                print("err", s, ex)
    T = pd.DataFrame(T); T = T[T.d >= "2007-01-01"]
    # the entry each route uses: tf -> B, mom -> C
    T = T[((T.sys == "tf") & (T.v == "B")) | ((T.sys == "mom") & (T.v == "C"))].copy()
    T["band"] = np.where(T.base < 24, "12-23", np.where(T.base < 36, "24-35", "36+"))
    last = T.dx.max()
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2021-01-01"), "2021+"), (pd.Timestamp("2007-01-01"), "2007+")):
        Z = T[T.d >= a]
        print(f"R| ===== {lab} (entries from {a.date()})", flush=True)
        for band in ("12-23", "24-35", "36+", "all 24+", "all"):
            Zb = Z if band == "all" else Z[Z.base >= 24] if band == "all 24+" else Z[Z.band == band]
            for mode, nm in (("live", "live route"), ("tf_all", "9/21 rules"), ("mom_all", "Momentum rules")):
                X = Zb[Zb["mode"] == mode]
                if len(X) < 5:
                    print(f"R|   base {band:7} {nm:15} n {len(X)}", flush=True); continue
                cg, dd = AC.port(X)
                print(f"R|   base {band:7} {nm:15} n {len(X):4} | win {(X.ret > 0).mean() * 100:3.0f}% | avg {X.ret.mean() * 100:+6.2f}% | median {X.ret.median() * 100:+5.1f}% | "
                      f"hold {X.hold.median():4.0f}d | 10-slot {cg:+6.1f}%/yr worst fall {dd:6.1f}%", flush=True)


if __name__ == "__main__":
    main()
