"""Top Bottom stock-future bots (BEL, LT, TMPV, TCS; buy only) with a TREND GATE (30 Nov 2026, Amritpal: "Why tmpv top bottom buy is triggered
in a downtrend" -> "Yes" to testing a gate). Live engine (topbottom_backtest.run_live): stock rules 1.5/3/3, buffer 0.05%, gap 1.5%, long only,
on the near-month futures from NSE bhavcopies (data/futures). Cost 0.1% a round trip.
Gates (known at the previous close; a gated day places no new buy-stop, open trades are untouched):
  NONE   as live
  D200   close above a RISING 200-day SMA (vs 20 days earlier)
  D50    close above a rising 50-day SMA
  W30    last completed week closed above a rising 30-week SMA (vs 4 weeks earlier)
Per stock and the 4-stock basket (1 lot each = equal notional here): trades, win %, profit factor, avg %, sum % a year, worst run of
losses (sum), for 2016-26 and the last 3 / 2 / 1 years. Prints a table."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
import topbottom_backtest as tbb  # noqa: E402

COST = 0.1


def fut(sym):
    x = pd.read_csv(f"data/futures/{sym}.csv", parse_dates=["Date"]).set_index("Date")[["Open", "High", "Low", "Close"]].dropna()
    return x[(x.High >= x.Low) & (x.index >= "2012-01-01")]


def gates(x):
    c = x.Close; s200 = c.rolling(200).mean(); s50 = c.rolling(50).mean()
    w = c.resample("W-FRI").last(); w30 = w.rolling(30).mean(); wok = (w > w30) & (w30 > w30.shift(4))
    wi = w.index.searchsorted(x.index, side="left") - 1
    W30 = np.array([bool(wok.iloc[k]) if k >= 0 else False for k in wi])
    g = {"NONE": None, "D200": ((c > s200) & (s200 > s200.shift(20))).shift(1, fill_value=False).to_numpy(),
         "D50": ((c > s50) & (s50 > s50.shift(10))).shift(1, fill_value=False).to_numpy(), "W30": W30}
    return g


def stats(T, a, b):
    Z = T[(T.d >= a) & (T.d < b)]
    if not len(Z):
        return "n 0"
    yrs = max(0.5, (min(b, T.d.max()) - a).days / 365.25)
    g = Z.pct[Z.pct > 0].sum(); l = -Z.pct[Z.pct < 0].sum()
    eq = Z.pct.cumsum(); dd = (eq - eq.cummax()).min()
    return f"n {len(Z):3} won {(Z.pct > 0).mean() * 100:3.0f}% PF {g / l if l else 9:4.2f} avg {Z.pct.mean():+5.2f}% sum {Z.pct.sum() / yrs:+6.1f}%/yr worst run {dd:6.1f}%"


def main():
    end = pd.Timestamp.today().normalize() + pd.Timedelta(days=1)
    P = [(pd.Timestamp("2016-01-01"), "2016-26"), (end - pd.DateOffset(years=3), "last 3y"), (end - pd.DateOffset(years=2), "last 2y"), (end - pd.DateOffset(years=1), "last 1y")]
    allT = {}
    for sym in ("BEL", "LT", "TMPV", "TCS"):
        x = fut(sym); G = gates(x)
        print(f"== {sym} ({x.index[0].date()} -> {x.index[-1].date()}, close {x.Close.iloc[-1]:.1f}, today: " +
              ", ".join(f"{k} {'ON' if v[-1] else 'off'}" for k, v in G.items() if v is not None) + ")")
        for gn, ok in G.items():
            p = tbb.Params.for_stocks(buffer_pct=0.05, gap_pct=1.5, long_only=True, long_ok=ok)
            t = tbb.run_live(x, p)
            if not len(t):
                continue
            T = pd.DataFrame(dict(d=pd.to_datetime(t.EntryDate), pct=(t.Exit / t.Entry - 1) * 100 - COST))
            allT.setdefault(gn, []).append(T)
            print(f"  {gn:4} | " + " | ".join(f"{lab}: {stats(T, a, end)}" for a, lab in P))
    print("== BASKET (4 stocks, 1 position each, sum of trade %)")
    for gn, L in allT.items():
        T = pd.concat(L).sort_values("d")
        print(f"  {gn:4} | " + " | ".join(f"{lab}: {stats(T, a, end)}" for a, lab in P))


if __name__ == "__main__":
    main()
