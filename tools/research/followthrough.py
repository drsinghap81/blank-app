"""Follow-through after a breakout (9 Dec 2026, Amritpal: reel on Minervini's "look for follow-through buying" - "the best trades emerge
and rally for several days on increased volume ... the best indication is when you're at a profit right away" -> "Yes" to a test).

Signals = candle_takeout.py's systems (NSE stocks, Yahoo daily 2015-26, survivors, point in time): dcup, flag, bottom, tight, base.
One event per stock per 20 sessions per system. Entry = next open after the signal day.
Check after k = 3 and 5 sessions (close of session t+k):
  profit  = close above the entry
  volume  = average volume over the k sessions / average of the 50 sessions before the signal   (>= 1.2 = 'increased')
  groups  : FT  = profit and volume >= 1.2  (the reel's follow-through)
            PLV = profit, volume < 1.2
            NO  = not in profit
Outcomes (0.4% round-trip cost): hold 63 sessions from entry; trail = first close below EMA21 (sell next open) from entry;
'after' = what holding adds from the check close to session 63 (the decision you'd make on day k).
Rules compared vs holding everything: cut1 = sell at the check close if NOT in profit; cut2 = sell unless FT.
Newest first (last 1 / 2 / 3 / 5 years). PILOT env = 150 stocks. Output data/research/followthrough(_pilot).json"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..")); sys.path.insert(0, HERE)
import flag_volume as FV  # noqa: E402
from confluence_test import sys_signals  # noqa: E402
from candle_takeout import dcup_days, bottom_days, st  # noqa: E402

PILOT = bool(os.environ.get("PILOT"))
GAP, H, COST, VR = 20, 63, 0.004, 1.2


def events(sym, x, sig, name):
    o, c, v = (x[k].to_numpy(float) for k in ("OPEN", "CLOSE", "VOL")); D = x.index; n = len(c); rows = []; last = -999
    e21 = pd.Series(c).ewm(span=21, adjust=False).mean().to_numpy()
    for t in np.where(sig)[0]:
        if t - last < GAP or D[t] < pd.Timestamp("2016-06-01") or t + H + 1 >= n or t < 60 or c[t] < 30:
            continue
        last = t; e = o[t + 1]; end = t + H
        base = np.nanmean(v[t - 50:t])
        if not base or not e:
            continue
        tr = None
        for q in range(t + 2, end + 1):
            if c[q] < e21[q] and q + 1 < n:
                tr = o[q + 1] / e - 1; break
        if tr is None:
            tr = c[end] / e - 1
        r = dict(sys=name, sym=sym, d=D[t], hold=c[end] / e - 1 - COST, trail=tr - COST)
        for k in (3, 5):
            q = t + k; pr = c[q] > e; vr = np.nanmean(v[t + 1:q + 1]) / base
            g = "FT" if pr and vr >= VR else ("PLV" if pr else "NO")
            r[f"g{k}"] = g; r[f"vr{k}"] = vr; r[f"chk{k}"] = c[q] / e - 1 - COST; r[f"after{k}"] = c[end] / c[q] - 1
            # trail exit that happened before the check stays; otherwise a cut sells at the check close
            r[f"cut1_{k}"] = r["hold"] if pr else r[f"chk{k}"]
            r[f"cut2_{k}"] = r["hold"] if g == "FT" else r[f"chk{k}"]
        rows.append(r)
    return rows


def summary(T):
    o = dict(n=int(len(T)), hold=st(T.hold), trail=st(T.trail))
    for k in (3, 5):
        o[f"day{k}"] = {g: dict(share=round(float((T[f'g{k}'] == g).mean()) * 100), hold=st(T[T[f'g{k}'] == g].hold),
                                after=st(T[T[f'g{k}'] == g][f'after{k}']), trail=st(T[T[f'g{k}'] == g].trail)) for g in ("FT", "PLV", "NO")}
        o[f"day{k}"]["cut if not in profit"] = st(T[f"cut1_{k}"]); o[f"day{k}"]["cut unless FT"] = st(T[f"cut2_{k}"])
    return o


def line(nm, lab, o):
    s = lambda d: f"{d['avg']:+.2f}/{d['pf']} n{d['n']}" if d else "-"  # noqa: E731
    print(f"R| {nm} | {lab} | hold63 {s(o['hold'])} | trail {s(o['trail'])}", flush=True)
    for k in (3, 5):
        D = o[f"day{k}"]
        print(f"R| {nm} | {lab} | day{k} | " + " | ".join(f"{g} {D[g]['share']}% hold {s(D[g]['hold'])} after {s(D[g]['after'])}" for g in ("FT", "PLV", "NO"))
              + f" | cut-if-loss {s(D['cut if not in profit'])} | cut-unless-FT {s(D['cut unless FT'])}", flush=True)


def main():
    P = FV.load(); rows = []
    for k_, (sym, x) in enumerate(P.items()):
        try:
            S = sys_signals(x)
            sig = {"dcup": dcup_days(x), "flag": S["flag"], "bottom": bottom_days(sym, x), "tight": S["tight"], "base": S["base"]}
            for nm, s_ in sig.items():
                rows += events(sym, x, s_, nm)
        except Exception as e:  # noqa: BLE001
            print("skip", sym, str(e)[:80])
        if k_ % 200 == 0:
            print("R| stocks", k_, "events", len(rows), flush=True)
    E = pd.DataFrame(rows); end = E.d.max(); res = dict(method=__doc__, systems={})
    for nm, T in list(E.groupby("sys")) + [("ALL", E)]:
        o = dict(all=summary(T))
        for y in (1, 2, 3, 5):
            o[f"last {y}y"] = summary(T[T.d > end - pd.DateOffset(years=y)])
        res["systems"][nm] = o
        for lab in ("last 1y", "last 2y", "last 3y", "last 5y", "all"):
            if o[lab]["n"]:
                line(nm, lab, o[lab])
    os.makedirs("data/research", exist_ok=True)
    json.dump(res, open("data/research/followthrough" + ("_pilot" if PILOT else "") + ".json", "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
