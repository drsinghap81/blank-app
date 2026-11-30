"""Rotation shift alone vs shift + confirmation, and the full cycle (1 Dec 2026, Amritpal: "Yes" to backtesting "rotation shift + Pulse/FII
confirmation within 4 weeks" vs rotation alone, after finding Pulse and FII buying lag the cycle).
India NSE sector indices vs Nifty 50, weekly RRG (app formulas). Entry = the close of the week the condition is met; result = return
relative to Nifty 13 / 26 weeks later. FII = NSDL fortnightly net flow into the matching sector as % of FII holdings there.
  A  Lagging -> Improving (alone)
  B  A + FII net buying (> 0) in a fortnight within the next 4 weeks: entry at the first week FII buying is seen (not before)
  C  Improving -> Leading (alone)
  D  C + FII buying within 4 weeks (same)
  E  Full cycle: Weakening -> Lagging -> Improving -> Leading within 16 weeks, entry on the week it reaches Leading
  F  E + FII buying within 4 weeks
  G  Weakening -> Leading (alone) - the one shift with an edge in rrg_shift_test
  W  warning: in Leading and FII buying > 3x the sector's normal fortnight -> next 13 weeks
Pulse history is only 1 year (group_pulse_charts) - too short for a 13/26-week test; reported separately as the 13-week view on the 1 year.
Periods: 2016-26, 2023+. Prints a table."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))

MAP = {"NIFTY BANK": "Financial Services", "NIFTY PRIVATE BANK": "Financial Services", "NIFTY PSU BANK": "Financial Services", "NIFTY FINANCIAL SERVICES": "Financial Services",
       "NIFTY IT": "Information Technology", "NIFTY PHARMA": "Healthcare", "NIFTY HEALTHCARE INDEX": "Healthcare", "NIFTY FMCG": "Fast Moving Consumer Goods",
       "NIFTY AUTO": "Automobile and Auto Components", "NIFTY METAL": "Metals & Mining", "NIFTY OIL & GAS": "Oil Gas & Consumable Fuels", "NIFTY ENERGY": "Oil Gas & Consumable Fuels",
       "NIFTY REALTY": "Realty", "NIFTY MEDIA": "Media Entertainment & Publication", "NIFTY CONSUMER DURABLES": "Consumer Durables", "NIFTY INFRASTRUCTURE": "Construction",
       "NIFTY CAPITAL MARKETS": "Financial Services", "NIFTY INDIA DEFENCE": "Capital Goods", "NIFTY CPSE": "Capital Goods", "NIFTY INDIA CONSUMPTION": "Consumer Services"}


def quad(r, m):
    return "Leading" if r >= 100 and m >= 100 else "Weakening" if r >= 100 else "Lagging" if m < 100 else "Improving"


def main():
    d = pd.read_csv("data/scan/index_ohlcv.csv.gz", parse_dates=["Date"])
    X = d.pivot_table(index="Date", columns="INDEX", values="Close").sort_index()
    f = pd.read_csv("data/research/fii_sector.csv", parse_dates=["end"])
    F = f.pivot_table(index="end", columns="sector", values="net").sort_index(); A = f.pivot_table(index="end", columns="sector", values="auc").sort_index()
    FN = (F / A * 100)
    b = X["NIFTY 50"].resample("W-FRI").last()
    ev = {k: [] for k in "ABCDEFGW"}; base = []
    for idx, sec in MAP.items():
        if idx not in X or sec not in FN:
            continue
        W = X[idx].resample("W-FRI").last(); rel = (W / b)
        rs = 100 * W / b; ratio = 100 * rs / rs.rolling(10).mean(); mom = (100 * ratio / ratio.shift(1)).rolling(3).mean()
        ok = ratio.notna() & mom.notna() & rel.notna()
        D = ratio.index[ok]; q = [quad(a, c) for a, c in zip(ratio[ok], mom[ok])]; rv = rel[ok].to_numpy()
        fl = FN[sec].dropna(); normal = fl.abs().rolling(24, min_periods=8).mean()
        def fwd(i, h):
            return (rv[i + h] / rv[i] - 1) * 100 if i + h < len(rv) else np.nan
        def fii_week(i, look=4):
            """first week j in [i, i+look] whose latest published fortnight (ending <= that week - 7 days, NSDL delay) shows net buying"""
            for j in range(i, min(len(D), i + look + 1)):
                k = fl.index.searchsorted(D[j] - pd.Timedelta(days=7), side="right") - 1
                if k >= 0 and fl.iloc[k] > 0:
                    return j
            return None
        for i in range(1, len(D)):
            if D[i] < pd.Timestamp("2016-01-01"):
                continue
            base.append((D[i], fwd(i, 13), fwd(i, 26)))
            sh = (q[i - 1], q[i])
            def add(key, j):
                if j is not None:
                    ev[key].append((D[j], fwd(j, 13), fwd(j, 26), idx))
            if sh == ("Lagging", "Improving"):
                add("A", i); add("B", fii_week(i))
            if sh == ("Improving", "Leading"):
                add("C", i); add("D", fii_week(i))
                # full cycle: walk back for Weakening -> Lagging -> Improving within 16 weeks
                seq = []; j = i
                while j > 0 and i - j <= 16:
                    if not seq or seq[-1] != q[j]:
                        seq.append(q[j])
                    j -= 1
                s = [x for k_, x in enumerate(seq) if k_ == 0 or x != seq[k_ - 1]]
                if s[:4] == ["Leading", "Improving", "Lagging", "Weakening"]:
                    add("E", i); add("F", fii_week(i))
            if sh == ("Weakening", "Leading"):
                add("G", i)
            if q[i] == "Leading":
                k = fl.index.searchsorted(D[i] - pd.Timedelta(days=7), side="right") - 1
                if k >= 24 and fl.iloc[k] > 3 * normal.iloc[k] and fl.iloc[k] > 0:
                    add("W", i)
    B = pd.DataFrame(base, columns=["d", "f13", "f26"])
    lab = dict(A="Lagging -> Improving", B="  + FII buying within 4 wks", C="Improving -> Leading", D="  + FII buying within 4 wks",
               E="Full cycle W>Lg>I>L (at Leading)", F="  + FII buying within 4 wks", G="Weakening -> Leading", W="Warning: Leading + FII buying > 3x normal")
    for a0, per in ((pd.Timestamp("2016-01-01"), "2016-26"), (pd.Timestamp("2023-01-01"), "2023+")):
        b0 = B[B.d >= a0]
        print(f"== {per}: any week 13w {b0.f13.mean():+.2f}% | 26w {b0.f26.mean():+.2f}%  (relative to Nifty 50)")
        for k in "ABCDEFGW":
            Z = pd.DataFrame(ev[k], columns=["d", "f13", "f26", "i"]).drop_duplicates(["d", "i"]); Z = Z[Z.d >= a0]
            if len(Z) < 3:
                print(f"   {lab[k]:42} n {len(Z)}"); continue
            z13, z26 = Z.f13.dropna(), Z.f26.dropna()
            print(f"   {lab[k]:42} n {len(Z):4} | 13w {z13.mean():+5.2f}% ({(z13 > 0).mean() * 100:3.0f}% beat) | 26w {z26.mean():+5.2f}% ({(z26 > 0).mean() * 100:3.0f}% beat)")


if __name__ == "__main__":
    main()
