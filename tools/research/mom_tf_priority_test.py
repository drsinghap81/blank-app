"""Momentum vs Cup 9/21: which should take the money first? (2 Dec 2026, Amritpal: "which trigger first 9/21 or Monthly ATH long cup,
will that make difference to returns").

A stock's breakout goes to ONE system by its base (12-23 months -> Cup 9/21, 24+ -> Momentum), so the question is only about the
shared money: when slots are full or two signals fill the same day, who gets the slot.
Trades: the live routes from tools/research/tf921_long_base_test.py (mode 'live'; Momentum = close-confirm entry C, Cup 9/21 = wick
entry B), full NSE 2007-26, 0.4% costs, open trades marked at the last close. One 10-slot pool, 10% of equity a trade.
Variants:
  A same-day ties by symbol (neutral)          B Momentum first on the same day      C Cup 9/21 first on the same day
  D Momentum first + keep 2 slots for Momentum (9/21 may use 8 at most)    E long cups (36+ month base) first, then Momentum, then 9/21
  F Momentum only           G Cup 9/21 only
Periods: last 2 years, 2021+, 2007+. Prints R| lines."""
import os
import sys

import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402


def port(X, prio, tf_max=10):
    """10-slot pool; X sorted by day then prio; a 9/21 trade is skipped when tf_max 9/21 trades are already open"""
    X = X.assign(_p=prio(X)).sort_values(["d", "_p", "sym"])
    eq = 1.0; op = []; peak = 1.0; mdd = 0.0; n = 0
    for r in X.itertuples():
        for p in sorted([p for p in op if p[0] <= r.d]):
            eq += p[1]; peak = max(peak, eq); mdd = min(mdd, eq / peak - 1)
        op = [p for p in op if p[0] > r.d]
        if len(op) < 10 and (r.sys != "tf" or sum(1 for p in op if p[2] == "tf") < tf_max):
            op.append((r.dx, 0.1 * eq * r.ret, r.sys)); n += 1
    for p in sorted(op):
        eq += p[1]; peak = max(peak, eq); mdd = min(mdd, eq / peak - 1)
    yrs = max((X.dx.max() - X.d.min()).days / 365.25, 1)
    return (max(eq, 1e-9) ** (1 / yrs) - 1) * 100, mdd * 100, n


def main():
    nif = yf.download(AC.BENCH, start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load(); T = []
    for s, x in P.items():
        try:
            T += TL.trades_for(s, x, reg, "live")
        except Exception as ex:  # noqa: BLE001
            print("err", s, ex)
    T = pd.DataFrame(T); T = T[T.d >= "2007-01-01"]
    T = T[((T.sys == "tf") & (T.v == "B")) | ((T.sys == "mom") & (T.v == "C"))].copy()
    last = T.dx.max()
    V = [("A neutral (by symbol)", lambda X: 0, 10, None),
         ("B Momentum first", lambda X: (X.sys == "tf").astype(int), 10, None),
         ("C Cup 9/21 first", lambda X: (X.sys == "mom").astype(int), 10, None),
         ("D Momentum first + 2 slots kept", lambda X: (X.sys == "tf").astype(int), 8, None),
         ("E long cup > Momentum > 9/21", lambda X: (X.sys == "tf").astype(int) * 2 + ((X.sys == "mom") & (X.base < 36)).astype(int), 10, None),
         ("F Momentum only", lambda X: 0, 10, "mom"),
         ("G Cup 9/21 only", lambda X: 0, 10, "tf")]
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2021-01-01"), "2021+"), (pd.Timestamp("2007-01-01"), "2007+")):
        Z = T[T.d >= a]
        same = Z.groupby("d").sys.nunique().gt(1).sum()
        print(f"R| ===== {lab}: {len(Z)} signals ({(Z.sys == 'mom').sum()} Momentum, {(Z.sys == 'tf').sum()} 9/21; "
              f"{same} days with both kinds filling)", flush=True)
        for nm, pr, tfm, only in V:
            X = Z if only is None else Z[Z.sys == only]
            cg, dd, n = port(X, pr, tfm)
            print(f"R|   {nm:34} | {cg:+6.1f}%/yr worst fall {dd:6.1f}% | trades taken {n}", flush=True)


if __name__ == "__main__":
    main()
