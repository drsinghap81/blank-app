"""9/21-only baskets from the whole NSE universe (2 Dec 2026, Amritpal: "Can you also make baskets of only 9/21 system by bringing stocks
from whole universe as per our existing strength filters").

Baskets (rebuilt at each month-end from data known then; equal weight, daily returns clipped +/-20%, 0.4% x turnover):
  topN-6m / topN-12m : the N liquid stocks (>= Rs 2 cr/day) with the best 6 / 12-month return, N = 10 / 20 / 30
  pulseN             : stocks passing the app's Pulse 'trending' rule (weighted RPI vs Nifty > 100, EMA 9 > EMA 21, above a rising
                       150-day SMA, within 25% of the 52-week high), the N with the best 6-month return
Systems on each basket's own line (only 9/21 exits):
  CUP  : the live Cup 9/21 (monthly ATH base 12+ months - any length - close above all highs, buy next day above + 0.15%,
         exit daily EMA 9 < EMA 21) via tf921_long_base_test.trades_for mode 'tf_all'
  X921 : EMA 9 crosses above EMA 21 while the line is above a rising 30-week SMA -> buy next day; exit at the next day after a close
         with EMA 9 < EMA 21. 0.4% round trip.
Each basket alone (all-in when in a trade) and the buy-and-hold line; periods last 2 years, 2021+, 2010+. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402

TL.KEEP_OPEN = True; TL.MINV, TL.COST = 0, 0.004


def x921(lv):
    e9, e21 = lv.ewm(span=9, adjust=False).mean(), lv.ewm(span=21, adjust=False).mean()
    wk = lv.resample("W-FRI").last(); s30 = wk.rolling(30).mean()
    ok = ((wk > s30) & (s30 > s30.shift(4))).shift(1).reindex(lv.index, method="ffill").fillna(False)
    up = (e9 > e21); T = []; i = 1; v = lv.values; idx = lv.index; n = len(v)
    while i < n - 1:
        if up.iloc[i] and not up.iloc[i - 1] and ok.iloc[i]:
            e = v[i + 1]; j = i + 1
            while j < n - 1 and up.iloc[j]:
                j += 1
            xo = j + 1 if j < n - 1 else n - 1
            T.append(dict(sym="", d=idx[i + 1], dx=idx[xo], ret=v[xo] / e - 1 - 0.004, open=xo == n - 1 and up.iloc[-1]))
            i = xo
        else:
            i += 1
    return pd.DataFrame(T)


def book(T, lv, a):
    """all-in when in a trade, cash otherwise: return a year, worst fall, time in market"""
    s = pd.Series(0.0, index=lv.index[lv.index >= a]); r = lv.pct_change().reindex(s.index).fillna(0)
    for t in T.itertuples():
        if t.d >= a:
            m = (s.index > t.d) & (s.index <= t.dx); s[m] = r[m]
            if t.d in s.index:
                s[t.d] -= 0.004
    eq = (1 + s).cumprod(); yrs = max((s.index[-1] - s.index[0]).days / 365.25, 0.5)
    return (eq.iloc[-1] ** (1 / yrs) - 1) * 100, (eq / eq.cummax() - 1).min() * 100, (s != 0).mean() * 100


def main():
    nif = yf.download("^NSEI", start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load()
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(C.index)
    C = C[C.index >= "2006-01-01"]; V = V.reindex(C.index)
    LQ = ((C * V).rolling(60, min_periods=40).median() >= 2e7).fillna(False)
    R1 = (C / C.shift(1) - 1).clip(-0.2, 0.2)
    nf = nif.reindex(C.index).ffill()
    rpi = lambda k: 100 * (C / C.shift(k)).div(nf / nf.shift(k), axis=0)  # noqa: E731
    wr = (rpi(10) + rpi(63) + rpi(126)) / 3
    e9, e21, s150 = C.ewm(span=9, adjust=False).mean(), C.ewm(span=21, adjust=False).mean(), C.rolling(150).mean()
    TR = ((wr > 100) & (e9 > e21) & (C > s150) & (s150 > s150.shift(20)) & (C >= 0.75 * C.rolling(250, min_periods=120).max())).fillna(False)
    LK = {126: C / C.shift(126) - 1, 252: C / C.shift(252) - 1}
    me = list(C.groupby(C.index.to_period("M")).tail(1).index)

    def line(L, N, pulse):
        ret = pd.Series(0.0, index=C.index); prev = set(); first = None
        for i, d in enumerate(me[:-1]):
            ok = LQ.loc[d] & LK[L].loc[d].notna() & (TR.loc[d] if pulse else True)
            pick = list(LK[L].loc[d][ok].sort_values(ascending=False).head(N).index)
            if len(pick) < max(5, N // 2):
                continue
            seg = (C.index > d) & (C.index <= me[i + 1]); fd = C.index[seg]
            ret[seg] = R1.loc[seg, pick].mean(axis=1).fillna(0)
            if len(fd):
                ret[fd[0]] -= 0.004 * (1.0 if not prev else len(set(pick) - prev) / len(pick)); first = first or fd[0]
            prev = set(pick)
        return 100 * (1 + ret[ret.index >= first]).cumprod()
    B = {}
    for N in (10, 20, 30):
        B[f"top{N}-6m"] = line(126, N, False); B[f"top{N}-12m"] = line(252, N, False); B[f"pulse{N}"] = line(126, N, True)
    last = C.index[-1]
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2021-01-01"), "2021+"), (pd.Timestamp("2010-01-01"), "2010+")):
        yrs = (last - a).days / 365.25
        print(f"R| ===== {lab}: Nifty 50 {((nif.iloc[-1] / nif.asof(a)) ** (1 / yrs) - 1) * 100:+.1f}%/yr", flush=True)
        for k, lv in B.items():
            x = pd.DataFrame({"O": lv, "H": lv, "L": lv, "C": lv, "V": 1e12})
            T = pd.DataFrame(TL.trades_for(k, x, reg, "tf_all")); T = T[T.v == "B"] if len(T) else T
            X = x921(lv)
            hold = lv[lv.index >= a]; hc = (hold.iloc[-1] / hold.iloc[0]) ** (1 / yrs) - 1; hd = (hold / hold.cummax() - 1).min()
            out = [f"hold {hc * 100:+5.1f}% {hd * 100:5.0f}%"]
            for nm, Z in (("CUP", T), ("X921", X)):
                Z = Z[Z.d >= a] if len(Z) else Z
                if len(Z):
                    cg, dd, tim = book(Z, lv, a)
                    out.append(f"{nm} {cg:+5.1f}% {dd:5.0f}% (n {len(Z)}, avg {Z.ret.mean() * 100:+.1f}%, win {(Z.ret > 0).mean() * 100:.0f}%, in {tim:.0f}%)")
                else:
                    out.append(f"{nm} no trades")
            print(f"R|   {k:10} | " + " | ".join(out), flush=True)
    # what is in the baskets now
    d = me[-1]
    for k, (L, N, pu) in {"top20-6m": (126, 20, False), "pulse20": (126, 20, True)}.items():
        ok = LQ.loc[d] & LK[L].loc[d].notna() & (TR.loc[d] if pu else True)
        print(f"R| {k} now ({d.date()}): " + ", ".join(LK[L].loc[d][ok].sort_values(ascending=False).head(N).index), flush=True)


if __name__ == "__main__":
    main()
