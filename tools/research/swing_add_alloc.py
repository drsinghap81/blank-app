"""Second-attempt swing-high add with LIVE sizing (2 Dec 2026, Amritpal: "Yes" to checking claude/swing-high-second-attempt-add-test.md
with the live allocator, as the 10 Nov pyramid test did).

Book, marked to market every day, starting fresh in each window with 1.0:
  - live routes (Cup 9/21 wick entry on 12-23 month bases, Momentum close entry on 24+), full NSE, entries / exits as in
    tools/research/swing_add_test.py (same trades, same add dates);
  - each buy risks 1% of equity to the system stop: Momentum = 30-week SMA, Cup 9/21 = EMA21 the day before (both at least 4%
    under the entry); max 10% of equity in a stock; 10 positions per system; shared cash; Cup 9/21 buys may not take cash below 15%
    of equity (the reserve kept for Momentum);
  - an add risks another 1% to the same reference on the add day (at least 4%), topped at 10% of equity in that stock, same cash
    rules as its system; sold with the trade;
  - 0.2% a side; same-day ties in 3 random orders (seeds 1-3), averaged.
Variants: none / ADD2 (2nd attempt, trade above) / ADD2C (2nd attempt, close above, next day) / ADD1 (1st cross) / ADDHH (10 Nov rule).
Windows: last 2y, 2021+, 2017+, 2007+. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402
from swing_add_test import adds_for  # noqa: E402

TL.KEEP_OPEN = True
SIDE = 0.002


def main():
    nif = yf.download(AC.BENCH, start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load(); TL.MINV, TL.COST = AC.MINV, AC.COST
    T = []
    for s, x in P.items():
        try:
            tt = TL.trades_for(s, x, reg, "live")
        except Exception:  # noqa: BLE001
            continue
        e21 = x.C.ewm(span=21, adjust=False).mean()
        wk = x.C.resample("W-FRI").last(); s30 = wk.rolling(30).mean()
        s30d = s30.shift(1).reindex(x.index, method="ffill")          # last COMPLETED week
        for t in tt:
            if not ((t["sys"] == "tf" and t["v"] == "B") or (t["sys"] == "mom" and t["v"] == "C")) or t["d"] < pd.Timestamp("2007-01-01"):
                continue
            ref = e21 if t["sys"] == "tf" else s30d
            prev = ref[ref.index < t["d"]]
            st = float(prev.iloc[-1]) if len(prev) and np.isfinite(prev.iloc[-1]) else t["e"] * 0.96
            t["stop"] = min(st, t["e"] * 0.96)
            try:
                a = adds_for(x, t)
            except Exception:  # noqa: BLE001
                a = {}
            for k, v in a.items():
                pr = ref[ref.index < v["da"]]
                r0 = float(pr.iloc[-1]) if len(pr) and np.isfinite(pr.iloc[-1]) else v["pa"] * 0.96
                t[k] = (v["da"], v["pa"], min(r0, v["pa"] * 0.96), v["ra"], v["R"])
            T.append(t)
    T = pd.DataFrame(T).reset_index(drop=True)
    syms = sorted(T.sym.unique())
    C = pd.DataFrame({s: P[s].C for s in syms}).sort_index(); C = C[C.index >= "2006-06-01"].ffill()
    days = C.index; col = {s: i for i, s in enumerate(syms)}; CA = C.to_numpy(float)
    print(f"R| trades {len(T)}; days {len(days)}", flush=True)
    VAR = ["none", "ADD2", "E21C", "E21B", "EITHER", "ADDHH"]

    def run(a, var, seed):
        rng = np.random.default_rng(seed)
        Z = T[T.d >= a].copy(); Z["tie"] = rng.random(len(Z))
        ent = {}
        for r in Z.sort_values(["d", "tie"]).itertuples():
            ent.setdefault(r.d, []).append(r)
        adds = {}
        if var != "none":
            for r in Z.itertuples():
                v = getattr(r, var, None)
                if isinstance(v, tuple):
                    adds.setdefault(v[0], []).append((r.Index, v))
        exits = {}
        for r in Z.itertuples():
            exits.setdefault(r.dx, []).append(r.Index)
        cash = 1.0; pos = {}; eqs = []; nadd = 0; nskip = 0
        dd = days[days >= a]
        for d in dd:
            i = days.get_loc(d)
            # exits first (at the trade's exit price)
            for k in exits.get(d, []):
                if k in pos:
                    p = pos.pop(k); cash += p["sh"] * T.at[k, "x"] * (1 - SIDE)
            eq = cash + sum(p["sh"] * (CA[i, col[p["sym"]]] if np.isfinite(CA[i, col[p["sym"]]]) else p["last"]) for p in pos.values())
            for r in ent.get(d, []):
                if r.dx <= d:
                    continue
                n_sys = sum(1 for p in pos.values() if p["sys"] == r.sys)
                if n_sys >= 10:
                    nskip += 1; continue
                risk = max((r.e - r.stop) / r.e, 0.04)
                val = min(0.01 * eq / risk, 0.10 * eq)
                floor = 0.15 * eq if r.sys == "tf" else 0.0
                val = min(val, cash - floor)
                if val < 0.01 * eq:
                    nskip += 1; continue
                cash -= val; pos[r.Index] = dict(sym=r.sym, sys=r.sys, sh=val * (1 - SIDE) / r.e, last=r.e)
            for k, (da, pa, ref, *_x) in adds.get(d, []):
                if k not in pos:
                    continue
                p = pos[k]; px_ = CA[i, col[p["sym"]]]
                cur = p["sh"] * (px_ if np.isfinite(px_) else pa)
                risk = max((pa - ref) / pa, 0.04)
                val = min(0.01 * eq / risk, 0.10 * eq - cur, cash - (0.15 * eq if p["sys"] == "tf" else 0.0))
                if val < 0.005 * eq:
                    continue
                cash -= val; p["sh"] += val * (1 - SIDE) / pa; nadd += 1
            for p in pos.values():
                v = CA[i, col[p["sym"]]]
                if np.isfinite(v):
                    p["last"] = v
            eqs.append(cash + sum(p["sh"] * p["last"] for p in pos.values()))
        e = pd.Series(eqs, index=dd)
        yrs = max((e.index[-1] - e.index[0]).days / 365.25, 0.5)
        return (e.iloc[-1] ** (1 / yrs) - 1) * 100, (e / e.cummax() - 1).min() * 100, nadd, e

    last = days[-1]
    NM = dict(none="no adds", ADD2="2nd attempt, trade above", ADD2C="2nd attempt, close above + next day", ADD1="1st cross of any swing high",
              ADDHH="10 Nov rule", E21C="near EMA 21: buy the close", E21B="near EMA 21: buy above that day's high", EITHER="2nd attempt OR near EMA 21 (first)")
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2021-01-01"), "2021+"), (pd.Timestamp("2017-01-01"), "2017+"),
                   (pd.Timestamp("2007-01-01"), "2007+")):
        print(f"R| ===== {lab}", flush=True)
        for var in VAR:
            res = [run(a, var, s) for s in (1, 2, 3)]
            cg = [r[0] for r in res]; dd_ = [r[1] for r in res]; na = np.mean([r[2] for r in res])
            e = res[0][3]; ys = e.resample("YE").last(); yr = (ys / ys.shift(1).fillna(1.0) - 1) * 100
            ad = [v for v in (T[var] if var in T else []) if isinstance(v, tuple) and v[0] >= a] if var != "none" else []
            st = (f" | per add n {len(ad)} avg {np.mean([v[3] for v in ad]) * 100:+.1f}% win {np.mean([v[3] > 0 for v in ad]) * 100:.0f}% "
                  f"R {np.nanmean([v[4] for v in ad]):+.2f}") if ad else ""
            print(f"R|   {NM[var]:38}{st} | {np.mean(cg):+6.1f}%/yr (seeds {min(cg):+.1f}..{max(cg):+.1f}) worst fall {np.mean(dd_):6.1f}% | adds {na:.0f}"
                  + (" | by year " + " ".join(f"{y.year}:{v:+.0f}" for y, v in yr.items()) if lab == "2017+" else ""), flush=True)


if __name__ == "__main__":
    main()
