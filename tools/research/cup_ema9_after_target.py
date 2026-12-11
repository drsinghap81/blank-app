"""Daily cup breakout: trail by 9 EMA only AFTER the cup-depth target is reached (11 Dec 2026, Amritpal, from a "9-EMA trailing stop
loss magic" chart: "Here trailing is by 9 ema even after pattern depth target is achieved. Two closes below 9 ema" -> "Yes" to a test).

Same cups, entries, stop, basket and costs as cup_swing_test.py (daily cups, the app's cup-close rules, buy-stop above the breakout
candle's high next session or within 5 sessions, stop = the breakout candle's low, risk <= 12%, Rs 5 L basket, 1% risk, max 10 open,
weak industry lanes skipped, 0.3% costs). Exits compared:
  T9      stop only until the target (rim + cup depth) trades; from then on exit after 2 closes in a row below EMA 9 (next open)  <- the chart
  T9BE    the same, and the stop moves to the entry price once the target trades
  E9      2 closes below EMA 9 from day one
  ST      Supertrend(10,3) turns red (the live 9/21 exit)
  921     EMA 9 < EMA 21 on the close (cup_swing_test's trail)
  DEPTH   sell at the target (120-session limit)
  T9R     (Amritpal, 11 Dec: "when a close of second red candle happens below low of the first red candle below 9 ema that's the exit")
          after the target: the first red candle (close < open) that closes below EMA 9 marks its low; exit (next open) when a later red
          candle closes below that low. A close back above EMA 9 clears the mark.
  E9R     the same red-candle rule from day one
Newest windows first. PILOT env = 150 stocks."""
import json
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import cup_swing_test as CS  # noqa: E402
from trend_scan import supertrend  # noqa: E402

EXITS = tuple(os.environ.get("EXITS", "T9,T9BE,E9,ST,921,DEPTH,T9R,E9R").split(","))


def walk(o, h, l, c, e9, e21, sdir, j0, stop, tgt, xr):
    n = len(c); hit = False; below = 0; ref = None
    for j in range(j0, n):
        if j > j0 and o[j] <= stop:
            return j, o[j], "stop"
        if l[j] <= stop:
            return j, stop, "stop"
        if xr == "DEPTH" and tgt:
            if j > j0 and o[j] >= tgt:
                return j, o[j], "target"
            if h[j] >= tgt:
                return j, tgt, "target"
        if xr == "DEPTH" and j - j0 >= 120 and j + 1 < n:
            return j + 1, o[j + 1], "time"
        if tgt and h[j] >= tgt:
            hit = True
        below = below + 1 if c[j] < e9[j] else 0
        red = c[j] < o[j]
        if c[j] >= e9[j]:
            ref = None
        elif red and ref is not None and c[j] < ref and j + 1 < n and (xr == "E9R" or (xr == "T9R" and hit)):
            return j + 1, o[j + 1], "red close below the first red low"
        elif red and ref is None and (xr == "E9R" or (xr == "T9R" and hit)):
            ref = l[j]
        if j + 1 >= n:
            break
        if xr in ("T9", "T9BE") and hit and below >= 2:
            return j + 1, o[j + 1], "9 EMA after target"
        if xr == "E9" and below >= 2:
            return j + 1, o[j + 1], "9 EMA"
        if xr == "ST" and sdir[j] < 0:
            return j + 1, o[j + 1], "supertrend"
        if xr == "921" and e9[j] < e21[j]:
            return j + 1, o[j + 1], "9/21"
    j = n - 1
    return j, c[j], "open"


def trades_for(sym, x, etf, lane_of):
    o, h, l, c, v = (x[k].to_numpy(float) for k in ("O", "H", "L", "C", "V")); D = x.index; n = len(c)
    val = (x.C * x.V).rolling(20).mean().to_numpy(float)
    e9 = x.C.ewm(span=9, adjust=False).mean().to_numpy(float); e21 = x.C.ewm(span=21, adjust=False).mean().to_numpy(float)
    sdir, _ = supertrend(h, l, c); sdir = np.asarray(sdir, float)
    K, B, Dp = 250, 20, (-0.08 if etf else -0.15)
    rm = pd.Series(h).rolling(K, min_periods=B + 3).max().shift(1).to_numpy(); out = []
    for i in range(30, n - 1):
        if not (c[i] > rm[i]):
            continue
        cu = CS.cup_at(h, c, i, K, B, Dp)
        if not cu:
            continue
        a, rim, age, dep = cu
        if not etf and (not np.isfinite(val[i]) or val[i] < 1e7 or c[i] < 50):
            continue
        ln = "etf" if etf else lane_of(sym, D[i]); trig = h[i] * 1.0015; stop0 = l[i]
        for ent in ("1", "5"):
            last = i + 1 if ent == "1" else min(n - 1, i + 5); fill = None
            for j in range(i + 1, last + 1):
                if l[j] <= stop0:
                    break
                if h[j] >= trig:
                    fill = (j, max(o[j], trig)); break
            if not fill:
                continue
            j0, e = fill
            if e > trig * 1.03 or (e - stop0) / e > 0.12 or e <= stop0:
                continue
            tgt = rim * (1 - dep) if rim * (1 - dep) > e else None
            for xr in EXITS:
                if xr == "T9BE":
                    jx, px, why = walk_be(o, h, l, c, e9, j0, stop0, tgt, e)
                else:
                    jx, px, why = walk(o, h, l, c, e9, e21, sdir, j0, stop0, tgt, xr)
                out.append(dict(sym=sym, ent=ent, xr=xr, etf=etf, lane=ln, age=int(age), d=D[j0], dx=D[jx], e=float(e), stop=float(stop0),
                                x=float(px), why=why, ret=px / e - 1 - CS.COST, R=(px - e) / (e - stop0), hit=bool(tgt and h[j0:jx + 1].max() >= tgt)))
    return out


def walk_be(o, h, l, c, e9, j0, stop, tgt, e):
    n = len(c); hit = False; below = 0
    for j in range(j0, n):
        if j > j0 and o[j] <= stop:
            return j, o[j], "stop" if not hit else "breakeven"
        if l[j] <= stop:
            return j, stop, "stop" if not hit else "breakeven"
        if tgt and h[j] >= tgt and not hit:
            hit = True; stop = max(stop, e)
        below = below + 1 if c[j] < e9[j] else 0
        if j + 1 >= n:
            break
        if hit and below >= 2:
            return j + 1, o[j + 1], "9 EMA after target"
    return n - 1, c[n - 1], "open"


def main():
    nifty = yf.download("^NSEI", start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    nifty.index = pd.to_datetime(nifty.index).tz_localize(None)
    P = CS.AC.load(); E = CS.load_etfs()
    print("R| stocks", len(P), "etfs", len(E), flush=True)
    C = pd.DataFrame({s: x.C for s, x in {**P, **E}.items()}).sort_index()
    V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(C.index)
    ok = C.notna().mean(axis=1) > 0.3; C, V = C[ok], V[ok]
    nif = nifty.reindex(C.index).ffill()
    G = json.load(open("data/scan/group_pulse.json")); IND = {}
    for r in (G.get("nse") or {}).get("rows") or []:
        m = [x["symbol"] for x in r["members"] if x["symbol"] in C.columns]
        if len(m) >= 3:
            IND[r["basic"]] = m
    ind_of = {s: k for k, v in IND.items() for s in v}
    LN = CS.CC.lanes(C[[c for c in C.columns if c in P]], V, nif, IND)

    def lane_of(sym, d):
        g = ind_of.get(sym)
        if not g or g not in LN.columns or d not in LN.index:
            return "none"
        return LN.at[d, g]
    T = []
    for s, x in {**P, **E}.items():
        try:
            T += trades_for(s, x, s in E, lane_of)
        except Exception as ex:  # noqa: BLE001
            print("err", s, ex)
    T = pd.DataFrame(T); T = T[(T.d >= "2016-06-01") & ~T.lane.isin(("weak", "fade", "bounce"))]
    print("R| trades", len(T), "| reached the cup-depth target:", f"{T[T.xr == 'T9'].hit.mean() * 100:.0f}%", flush=True)
    res = {}
    for ent in ("1", "5"):
        for xr in EXITS:
            S = T[(T.ent == ent) & (T.xr == xr)]
            st = CS.tstats(S); b = {w: CS.basket(S, C, s0) for w, s0 in CS.WINDOWS}
            why = S.why.value_counts(normalize=True).mul(100).round().astype(int).to_dict()
            res[f"{ent}|{xr}"] = dict(trades=st, basket=b, why=why)
            print(f"R| entry {'next session' if ent == '1' else '5 sessions'} | exit {xr:5s} | trades {st} | exits {why}", flush=True)
            print("R|      " + " | ".join(f"{w}: {v['cagr']}%/yr, fall {v['dd']}%, {v['trades']} trades" for w, v in b.items()), flush=True)
    os.makedirs("data/research", exist_ok=True)
    json.dump(dict(method=__doc__, results=res), open("data/research/cup_ema9_after_target" + ("_pilot" if os.environ.get("PILOT") else "") + ".json", "w"), indent=0, default=str)


if __name__ == "__main__":
    main()
