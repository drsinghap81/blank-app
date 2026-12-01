"""Which equity / debt / gold proportion is best? (2 Dec 2026, Amritpal: "Will any other proportion will be better" after the thirds test,
claude/super-equity-debt-gold-thirds-test.md).

Grid: equity 20-90%, gold 0-50%, debt the rest (steps of 10), quarterly rebalance, 0.1% a rebalance trade, no tax (thirds_basket.run).
  India (Rs): equity = Nifty 50 + Nasdaq 100 half each (NIFTYBEES + MON100; also Nifty only), debt = short-term debt fund, gold = GOLDBEES
  Super (A$): equity = VGS, debt = term deposit (RBA cash + margin, after 15% tax), gold = GOLD (super_sip prices; super tax not modelled)
  US (US$):  equity = SPY, debt = BIL (T-bills), gold = GLD
Score = return a year / worst fall (the calmer the better per point of return). Overfitting check: the same grid on 2016-2020 and on
2021-now separately - a mix is robust only if it ranks well in both halves. Prints R| lines."""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import thirds_basket as TB  # noqa: E402


def grid():
    for e in range(20, 100, 10):
        for g in range(0, 60, 10):
            d = 100 - e - g
            if d >= 0:
                yield e, d, g


def table(P, eq, debt, gold, label, starts=("2016-01-01",), halves=(("2016-01-01", "2020-12-31"), ("2021-01-01", None))):
    rows = []
    for e, d, g in grid():
        w = {k: v * e / 100 for k, v in eq.items()}
        if d:
            w[debt] = w.get(debt, 0) + d / 100
        if g:
            w[gold] = w.get(gold, 0) + g / 100
        o = {}
        for nm, (a, b) in (("full", (starts[0], None)),) + tuple((f"h{i}", h) for i, h in enumerate(halves)):
            X = P.loc[:b] if b else P
            r = TB.run(X, w, a)
            o[nm] = r
        if not all(o.values()):
            continue
        rows.append(dict(mix=f"E{e} D{d} G{g}", e=e, d=d, g=g, **{f"{k}_r": v["twr"] * 100 for k, v in o.items()},
                         **{f"{k}_dd": v["dd"] * 100 for k, v in o.items()}, sip=o["full"]["irr"] * 100))
    T = pd.DataFrame(rows)
    for k in ("full", "h0", "h1"):
        T[k + "_s"] = T[k + "_r"] / T[k + "_dd"].abs()
        T[k + "_rank"] = T[k + "_s"].rank(ascending=False)
    T["worst_rank"] = T[["h0_rank", "h1_rank"]].max(axis=1)
    print(f"R| ===== {label}: {len(T)} mixes (E equity / D debt / G gold %), 2016-now; halves 2016-20 and 2021-now", flush=True)

    def line(r, tag=""):
        print(f"R|   {tag}{r.mix:13} | 2016-now {r.full_r:+5.1f}%/yr fall {r.full_dd:6.1f}% (SIP {r.sip:+5.1f}%) | 2016-20 {r.h0_r:+5.1f}% {r.h0_dd:6.1f}% "
              f"| 2021-now {r.h1_r:+5.1f}% {r.h1_dd:6.1f}% | rank full {r.full_rank:.0f}, halves {r.h0_rank:.0f}/{r.h1_rank:.0f}", flush=True)
    print("R|  best return per point of fall, steady in both halves (worst half rank):", flush=True)
    for r in T.sort_values(["worst_rank", "full_rank"]).head(6).itertuples():
        line(r)
    for cap in (10, 15, 20, 25):
        Z = T[(T.full_dd >= -cap) & (T.h0_dd >= -cap) & (T.h1_dd >= -cap)]
        if len(Z):
            line(Z.sort_values("full_r", ascending=False).iloc[0], f"best return, fall <= {cap}%: ")
    for m in ("E30 D40 G30", "E40 D30 G30", "E40 D40 G20", "E50 D30 G20", "E50 D20 G30", "E60 D20 G20", "E60 D30 G10", "E80 D0 G20", "E90 D0 G10"):
        z = T[T.mix == m]
        if len(z):
            line(z.iloc[0], "ref ")
    th = TB.run(P, {**{k: v / 3 for k, v in eq.items()}, debt: 1 / 3, gold: 1 / 3}, starts[0])
    if th:
        print(f"R|   ref THIRDS 33/33/33  | 2016-now {th['twr'] * 100:+5.1f}%/yr fall {th['dd'] * 100:6.1f}%", flush=True)


def main():
    import super_sip as S
    # India
    Y = TB.yh(["NIFTYBEES.NS", "GOLDBEES.NS", "MON100.NS"]).rename(columns=lambda c: c.replace(".NS", ""))
    std = TB.mf("ICICI Prudential Short Term Fund")
    P = Y.join(pd.DataFrame({"STD": std}), how="left").ffill(limit=7); P = P[P.index.dayofweek < 5]
    table(P, {"NIFTYBEES": .5, "MON100": .5}, "STD", "GOLDBEES", "India (Rs), equity = Nifty + Nasdaq 100 half each")
    table(P, {"NIFTYBEES": 1}, "STD", "GOLDBEES", "India (Rs), equity = Nifty only")
    # Super
    A = S.load(["VGS", "GOLD", "IVV"]).ffill(limit=5); A["TD"] = S.td_series(A.index)
    table(A, {"VGS": 1}, "TD", "GOLD", "Super (A$), equity = VGS, debt = term deposit")
    # US
    U = TB.yh(["SPY", "BIL", "GLD"]); U = U[U.index.dayofweek < 5].ffill(limit=5)
    table(U, {"SPY": 1}, "BIL", "GLD", "US (US$), equity = SPY, debt = T-bills")


if __name__ == "__main__":
    main()
