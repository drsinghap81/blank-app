"""Super basket, rebalanced quarterly (30 Nov 2026, Amritpal: "suggest me a basket that we rebalance quarterly or so I am not sure").
Member Direct ETFs only (super_sip.py data: Yahoo .AX dividend-adjusted, glitch-cut; synthetic term deposit TD = RBA cash rate + 0.75%,
interest taxed 15%). A$1,000 arrives every fortnight and buys the holding furthest BELOW its target weight (one A$10 trade).
At each quarter start: trade every holding back to its target (A$10 a trade, 0.1% spread; trades under A$500 skipped).
Tax as a super fund: realised gains 15% (< 12 months) / 10% (longer), FIFO lots, losses carried; 'x after exit' = after 10% on what is
left unrealised. Dividend tax / franking not modelled.
Baskets:
  fixed  IVV 100 | VGS 100 | NDQ 100 | DHHF 100 | GROWTH IVV 40 / NDQ 20 / STW 25 / GOLD 15
         GROWTH+TD IVV 35 / NDQ 15 / STW 20 / GOLD 15 / TD 15 | WORLD VGS 60 / STW 25 / GOLD 15 | 60/40 VGS 40 / STW 20 / VAF 25 / TD 15
  strength (picked each quarter from ETFs above a rising 30-week SMA, by 6-month return; an empty slot -> TD):
         TOP4 equal weight | TOP2 + CORE (IVV 50 / STW 20 fixed + top 2 at 15% each) | TOP4 ATH (last month closed at an all-time high)
Starts 2016, 2018, 2021, 2023; valued now. Prints R| lines and today's strength picks."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import super_sip as S  # noqa: E402

MINTRADE = 500.0


def fixed(w):
    return lambda P, F, y: dict(w)


def strength(n, gate="UP", core=None, slot=None):
    def f(P, F, y):
        ok = F[gate].iloc[y] & S_UE & F["R6"].iloc[y].notna()
        c = F["R6"].iloc[y][ok].drop([k for k in (core or {})] + ["TD"], errors="ignore").sort_values(ascending=False).head(n)
        w = dict(core or {}); each = slot if slot else (1 - sum(w.values())) / n
        for k in c.index:
            w[k] = w.get(k, 0) + each
        left = 1 - sum(w.values())
        if left > 1e-9:
            w["TD"] = w.get("TD", 0) + left
        return w
    return f


def run(P, F, target, start):
    D = P.index; days = np.where(D >= start)[0]; px = P.to_numpy(); ci = {c: k for k, c in enumerate(P.columns)}
    lots = {}; cash = 0.0; units = 0.0; nav = []; cfs = []; trades = 0; tax = 0.0; loss = [0.0]; W = {}
    contrib = set(days[::S.STEP]); qstart = {days[0]} | {d for d in days[1:] if D[d].quarter != D[d - 1].quarter}

    def price(a, d):
        p = px[d][ci[a]]
        return None if np.isnan(p) else p

    def value(d):
        return cash + sum(q * (price(a, d) or 0) for a, L in lots.items() for q, _, _ in L)

    def fee(a):
        return 0.0 if a == "TD" else S.BROK

    def buy(a, amt, d):
        nonlocal cash, trades
        p = price(a, d)
        if p is None or amt - fee(a) <= 0:
            return
        p0 = p * (1 + (0 if a == "TD" else S.SPREAD))
        lots.setdefault(a, []).append([(amt - fee(a)) / p0, p0, D[d]]); cash -= amt; trades += 1

    def sell(a, amt, d):
        nonlocal cash, trades, tax
        p = price(a, d)
        if p is None:
            return
        sp = p * (1 - (0 if a == "TD" else S.SPREAD)); need = amt / sp; got = 0.0; t = 0.0
        L = lots.get(a, [])
        while L and need > 1e-12:
            q, c, bd = L[0]; take = min(q, need); g = take * (sp - c)
            if a != "TD":
                if g > 0:
                    use = min(loss[0], g); g -= use; loss[0] -= use; t += g * (0.10 if (D[d] - bd).days >= 365 else 0.15)
                else:
                    loss[0] += -g
            got += take * sp; need -= take; L[0][0] -= take
            if L[0][0] <= 1e-12:
                L.pop(0)
        if not L:
            lots.pop(a, None)
        cash += got - t - fee(a); tax += t; trades += 1

    for d in days:
        val = value(d); unit = val / units if units > 0 and val > 0 else 1.0
        if d in qstart and d > 0:
            W = {a: w for a, w in target(P, F, d - 1).items() if a in ci and price(a, d) is not None}
            s = sum(W.values()); W = {a: w / s for a, w in W.items()} if s > 0 else {"TD": 1.0}
            if val > 0:
                cur = {a: sum(q for q, _, _ in L) * price(a, d) for a, L in lots.items() if price(a, d) is not None}
                for a in list(cur):                                    # sells first
                    diff = cur[a] - W.get(a, 0) * val
                    if diff > MINTRADE or (a not in W and cur[a] > 0):
                        sell(a, cur[a] if a not in W else diff, d)
                val = value(d)
                cur = {a: sum(q for q, _, _ in L) * price(a, d) for a, L in lots.items()}
                for a, w in W.items():
                    gap = w * val - cur.get(a, 0)
                    if gap > MINTRADE and cash > MINTRADE:
                        buy(a, min(gap, cash), d)
        if d in contrib and d > 0:
            if not W:
                W = {a: w for a, w in target(P, F, d - 1).items() if a in ci and price(a, d) is not None}
                s = sum(W.values()); W = {a: w / s for a, w in W.items()}
            units += S.AMT / unit; cash += S.AMT; cfs.append((D[d], -S.AMT))
            val = value(d)
            cur = {a: sum(q for q, _, _ in L) * (price(a, d) or 0) for a, L in lots.items()}
            a = max(W, key=lambda k: W[k] * val - cur.get(k, 0))
            buy(a, cash, d)
        val = value(d)
        nav.append(val / units if units > 0 else 1.0)
    nav = np.array(nav); yrs = (D[days[-1]] - D[days[0]]).days / 365.25; final = value(days[-1])
    unreal = sum(q * ((price(a, days[-1]) or c) - c) for a, L in lots.items() if a != "TD" for q, c, _ in L)
    cfs.append((D[days[-1]], final)); paid = -sum(x for _, x in cfs[:-1])
    return dict(twr=(nav[-1] / nav[0]) ** (1 / yrs) - 1, dd=(nav / np.maximum.accumulate(nav) - 1).min(), irr=S.xirr(cfs),
                mult=final / paid, mult_x=(final - 0.10 * max(0, unreal - loss[0])) / paid, tax=tax / paid, trades=trades,
                hold=", ".join(f"{a} {sum(q for q, _, _ in L) * (price(a, days[-1]) or 0) / final * 100:.0f}%" for a, L in
                               sorted(lots.items(), key=lambda kv: -sum(q for q, _, _ in kv[1]) * (price(kv[0], days[-1]) or 0))[:6]))


S_UE = None


def main():
    global S_UE
    codes = list(S.U[S.U.type.isin(["etf", "lic"])].code)
    P = S.load(codes).ffill(limit=5); P["TD"] = S.td_series(P.index); F = S.features(P)
    S_UE = pd.Series([c != "TD" for c in P.columns], index=P.columns)
    B = [("IVV 100", fixed({"IVV": 1})), ("VGS 100", fixed({"VGS": 1})), ("NDQ 100", fixed({"NDQ": 1})), ("DHHF 100", fixed({"DHHF": 1})),
         ("TD 100", fixed({"TD": 1})),
         ("GROWTH IVV40 NDQ20 STW25 GOLD15", fixed({"IVV": .40, "NDQ": .20, "STW": .25, "GOLD": .15})),
         ("GROWTH+TD IVV35 NDQ15 STW20 GOLD15 TD15", fixed({"IVV": .35, "NDQ": .15, "STW": .20, "GOLD": .15, "TD": .15})),
         ("WORLD VGS60 STW25 GOLD15", fixed({"VGS": .60, "STW": .25, "GOLD": .15})),
         ("60/40 VGS40 STW20 VAF25 TD15", fixed({"VGS": .40, "STW": .20, "VAF": .25, "TD": .15})),
         # 2 Dec 2026 (Amritpal: "test a mix of equal proportion for equity debt and gold"): thirds, rebalanced quarterly
         ("THIRDS VGS33 VAF33 GOLD33", fixed({"VGS": 1 / 3, "VAF": 1 / 3, "GOLD": 1 / 3})),
         ("THIRDS IVV33 VAF33 GOLD33", fixed({"IVV": 1 / 3, "VAF": 1 / 3, "GOLD": 1 / 3})),
         ("THIRDS STW33 VAF33 GOLD33", fixed({"STW": 1 / 3, "VAF": 1 / 3, "GOLD": 1 / 3})),
         ("THIRDS VGS33 TD33 GOLD33", fixed({"VGS": 1 / 3, "TD": 1 / 3, "GOLD": 1 / 3})),
         ("THIRDS eq VGS22 STW11 / VAF33 / GOLD33", fixed({"VGS": 2 / 9, "STW": 1 / 9, "VAF": 1 / 3, "GOLD": 1 / 3})),
         ("TOP4 strength", strength(4)), ("TOP4 ATH", strength(4, "ATH")),
         ("CORE IVV50 STW20 + TOP2 x15%", strength(2, "UP", {"IVV": .50, "STW": .20}, .15))]
    if os.environ.get("ONLY"):                      # e.g. ONLY=THIRDS,GROWTH,60/40,IVV 100
        keep = os.environ["ONLY"].split(","); B = [b for b in B if any(b[0].startswith(k) for k in keep)]
    for st in ("2023-01-01", "2021-01-01", "2018-01-01", "2016-01-01"):
        print(f"R| ===== started {st[:4]}: A${S.AMT:,.0f} a fortnight, quarterly rebalance, valued {P.index[-1]:%d %b %Y}", flush=True)
        for nm, fn in B:
            o = run(P, F, fn, pd.Timestamp(st))
            print(f"R|   {nm:40} | TWR {o['twr'] * 100:+6.1f}%/yr fall {o['dd'] * 100:6.1f}% XIRR {o['irr'] * 100:+6.1f}% value x{o['mult']:.2f} "
                  f"(x{o['mult_x']:.2f} after exit) tax {o['tax'] * 100:4.1f}% trades {o['trades']:4} | now: {o['hold']}", flush=True)
    y = len(P) - 1
    for nm, fn in [b for b in B if b[0].startswith(("TOP", "CORE"))]:
        print(f"R| today {nm}: " + ", ".join(f"{a} {w * 100:.0f}%" for a, w in fn(P, F, y).items()), flush=True)


if __name__ == "__main__":
    main()
