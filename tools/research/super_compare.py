"""Super baskets vs AustralianSuper BALANCED, calendar years (30 Nov 2026, Amritpal: "tell me which combination will work best as I will
allocate existing super and the fortnightly in to %age proportion accordingly, I need a comparison how it performs with what currently
I have Australian super balanced one").
Baskets: Member Direct ETFs (Yahoo .AX, dividend-adjusted = ETF fees already in the price), rebalanced to target at each quarter start.
CASH = Member Direct cash account: RBA cash rate + 1.0% (5.60% today vs 4.60% cash rate), interest taxed 15%.
Tax: a super fund's crediting rate already has tax taken (incl. a provision for capital gains). For the baskets every year's return is
cut by 10% (gain x 0.9, loss x 0.9) ~ the 10% CGT on gains held > 12 months; dividend tax vs franking credits taken as a wash.
Member Direct fee: A$150 a year + A$10 a trade (about 12 trades a year) -> shown as % of balance at A$25k / 50k / 100k.
Balanced: AustralianSuper Balanced calendar-year crediting returns (net of investment fees and tax), as compiled at
thevirtuouscollective.com ("official calendar-year crediting return"); 2026 = not available (YTD not compiled).
Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import super_sip as S  # noqa: E402

BAL = {2016: 8.25, 2017: 13.59, 2018: 1.21, 2019: 17.03, 2020: 5.49, 2021: 14.99, 2022: -4.76, 2023: 8.96, 2024: 10.53, 2025: 8.69}
B = {
    "GROWTH  IVV40 NDQ20 STW25 GOLD15": {"IVV": .40, "NDQ": .20, "STW": .25, "GOLD": .15},
    "GROWTH+CASH IVV35 NDQ15 STW20 GOLD15 CASH15": {"IVV": .35, "NDQ": .15, "STW": .20, "GOLD": .15, "CASH": .15},
    "CORE  IVV50 STW25 NDQ15 GOLD10": {"IVV": .50, "STW": .25, "NDQ": .15, "GOLD": .10},
    "WORLD  VGS60 STW25 GOLD15": {"VGS": .60, "STW": .25, "GOLD": .15},
    "INDEX 70/30  VGS70 STW30 (~DIY Mix)": {"VGS": .70, "STW": .30},
    "S&P 500  IVV100": {"IVV": 1.0},
    "BAL-LIKE VGS45 STW30 VAF10 GOLD5 CASH10": {"VGS": .45, "STW": .30, "VAF": .10, "GOLD": .05, "CASH": .10},
}


def cash_series(D):
    td = S.td_series(D)                    # cash rate + 0.75% after tax; lift the premium to +1.0% (Member Direct cash 5.60% vs 4.60%)
    r = td.pct_change().fillna(0) + (0.25 / 100 * 0.85) / 365.25 * np.r_[0, np.diff(D.values).astype("timedelta64[D]").astype(float)]
    return (1 + r).cumprod()


def basket_nav(P, w):
    R = P[list(w)].pct_change().fillna(0); D = P.index
    q = pd.Series(D.quarter, index=D); newq = (q != q.shift()).to_numpy()
    cur = np.array([w[k] for k in w], float); nav = [1.0]
    for i in range(1, len(D)):
        if newq[i]:
            cur = np.array([w[k] for k in w], float) * nav[-1]
        cur = cur * (1 + R.iloc[i].to_numpy())
        nav.append(cur.sum())
    return pd.Series(nav, index=D)


def main():
    codes = sorted({k for w in B.values() for k in w if k != "CASH"})
    P = S.load(codes).ffill(limit=5)
    P = P[P.index >= "2015-07-01"].dropna()
    P["CASH"] = cash_series(P.index)
    print(f"R| data {P.index[0]:%Y-%m-%d} -> {P.index[-1]:%Y-%m-%d}; first year counted 2016", flush=True)
    yrs = list(range(2016, 2027))
    rows = {}
    for nm, w in B.items():
        nav = basket_nav(P, w); ye = nav.resample("YE").last(); yr = ye.pct_change().dropna() * 100
        yr.index = yr.index.year; yr = yr[yr.index >= 2016] * 0.9
        m = nav.resample("ME").last(); dd = (m / m.cummax() - 1).min() * 100
        rows[nm] = (yr, dd)
    print("R| calendar-year returns after tax (baskets x0.9), BEFORE the Member Direct fee:", flush=True)
    print("R|   " + f"{'':44}" + " ".join(f"{y:>6}" for y in yrs) + "   CAGR 16-25  worst yr  worst fall", flush=True)
    b = pd.Series(BAL)
    print("R|   " + f"{'AustralianSuper Balanced (crediting rate)':44}" + " ".join(f"{b.get(y, np.nan):+6.1f}" if y in BAL else f"{'n/a':>6}" for y in yrs)
          + f"   {((1 + b / 100).prod() ** (1 / len(b)) - 1) * 100:+6.1f}%    {b.min():+5.1f}%      n/a", flush=True)
    for nm, (yr, dd) in rows.items():
        y10 = yr[(yr.index >= 2016) & (yr.index <= 2025)]
        print("R|   " + f"{nm:44}" + " ".join(f"{yr.get(y, np.nan):+6.1f}" for y in yrs)
              + f"   {((1 + y10 / 100).prod() ** (1 / len(y10)) - 1) * 100:+6.1f}%    {y10.min():+5.1f}%    {dd:+6.1f}%", flush=True)
    print("R| Member Direct cost (A$150 + ~12 trades x A$10 = A$270 a year): A$25k 1.08%/yr, A$50k 0.54%, A$100k 0.27%, A$200k 0.14%", flush=True)
    print("R| years the basket beat Balanced (2016-25, after tax, before the MD fee): " +
          " | ".join(f"{nm.split()[0]} {sum(1 for y in BAL if rows[nm][0].get(y, -99) > BAL[y])}/10" for nm in rows), flush=True)
    # growth of the user's kind of account: A$25k now + A$1,000 a fortnight, over 2016-25 calendar returns, with the fee at each balance
    print("R| A$25,000 start + A$1,000 a fortnight, 2016-25 (10 years), value at the end:", flush=True)

    def grow(ret, fee):
        v = 25000.0
        for y in range(2016, 2026):
            r = ret[y] / 100
            for _ in range(26):
                v = v * (1 + r) ** (1 / 26) + 1000
            if fee:
                v -= 270.0
        return v
    print(f"R|   Balanced: A${grow(BAL, False):,.0f}", flush=True)
    for nm, (yr, dd) in rows.items():
        print(f"R|   {nm:44}: A${grow(yr.to_dict(), True):,.0f} (after the A$270/yr Member Direct cost)", flush=True)


if __name__ == "__main__":
    main()
