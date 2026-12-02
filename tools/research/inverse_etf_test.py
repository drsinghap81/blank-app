"""Our systems on world inverse (bear) ETFs (2 Dec 2026, Amritpal: "Put all such world inverse etfs into our app systems").
Each inverse ETF in tools/fund_scan.py (INVERSE_US + INVERSE_ASX), Yahoo daily since listing, 0.2% a side:
  MOM / CUP : the live routes (tf921_long_base_test.trades_for 'live': Momentum close-confirm on 24+ month monthly-ATH bases, Cup 9/21
              wick entry on 12-23 month bases) - no liquidity filter
  STAGE2    : weekly close above a rising 30-week SMA -> buy next week's open; exit on a weekly close below it
  X921      : daily EMA 9 crosses above EMA 21 while above a rising 30-week SMA -> buy next day; exit after a close with EMA 9 < EMA 21
  HOLD      : buy and hold since listing
Per ETF: trades, win, average, compounded result of all trades, time in the market; and all ETFs pooled (avg trade). Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import tf921_long_base_test as TL  # noqa: E402
from basket921_test import x921  # noqa: E402
from fund_scan import INVERSE_US, INVERSE_ASX  # noqa: E402

TL.KEEP_OPEN = True; TL.MINV, TL.COST = 0, 0.004


def stage2(x):
    wk = x.C.resample("W-FRI").last().dropna(); s30 = wk.rolling(30).mean(); up = (wk > s30) & (s30 > s30.shift(4))
    T = []; i = 31; o = x.O
    while i < len(wk) - 1:
        if up.iloc[i] and not up.iloc[i - 1]:
            d0 = wk.index[i]; e_ = o[o.index > d0]
            if not len(e_):
                break
            e = float(e_.iloc[0]); j = i + 1
            while j < len(wk) - 1 and wk.iloc[j] >= s30.iloc[j]:
                j += 1
            xo = o[o.index > wk.index[j]]; xp = float(xo.iloc[0]) if len(xo) and j < len(wk) - 1 else float(x.C.iloc[-1])
            T.append(dict(d=e_.index[0], ret=xp / e - 1 - 0.004)); i = j + 1
        else:
            i += 1
    return pd.DataFrame(T)


def main():
    L = {**{k: (k, v) for k, v in INVERSE_US.items()}, **{k: (k + ".AX", v) for k, v in INVERSE_ASX.items()}}
    D = yf.download([t for t, _ in L.values()], period="max", auto_adjust=True, progress=False, group_by="ticker")
    pool = {k: [] for k in ("MOM", "CUP", "STAGE2", "X921")}
    for k, (t, nm) in L.items():
        try:
            x = D[t].dropna(subset=["Close"]).rename(columns={"Open": "O", "High": "H", "Low": "L", "Close": "C", "Volume": "V"})
        except Exception:  # noqa: BLE001
            print(f"R| {k}: no data", flush=True); continue
        if len(x) < 300:
            print(f"R| {k}: only {len(x)} days", flush=True); continue
        yrs = (x.index[-1] - x.index[0]).days / 365.25; hold = ((x.C.iloc[-1] / x.C.iloc[0]) ** (1 / yrs) - 1) * 100
        athd = (x.C.iloc[-1] / x.C.max() - 1) * 100
        out = []
        T = pd.DataFrame(TL.trades_for(k, x, {}, "live"))
        if len(T):
            T = T[((T.sys == "tf") & (T.v == "B")) | ((T.sys == "mom") & (T.v == "C"))]
        for nmx, Z in (("MOM", T[T.sys == "mom"] if len(T) else T), ("CUP", T[T.sys == "tf"] if len(T) else T), ("STAGE2", stage2(x)), ("X921", x921(x.C))):
            if len(Z):
                pool[nmx] += list(Z.ret)
                out.append(f"{nmx} {len(Z)} tr, win {(Z.ret > 0).mean() * 100:.0f}%, avg {Z.ret.mean() * 100:+.1f}%, all {((1 + Z.ret).prod() - 1) * 100:+.0f}%")
            else:
                out.append(f"{nmx} none")
        print(f"R| {k:5} {nm[:34]:34} since {x.index[0].date()} | hold {hold:+6.1f}%/yr, {athd:+.0f}% from its high | " + " | ".join(out), flush=True)
    for nmx, v in pool.items():
        v = np.array(v)
        if len(v):
            print(f"R| POOLED {nmx}: {len(v)} trades, win {(v > 0).mean() * 100:.0f}%, avg {v.mean() * 100:+.2f}%, median {np.median(v) * 100:+.2f}%", flush=True)


if __name__ == "__main__":
    main()
