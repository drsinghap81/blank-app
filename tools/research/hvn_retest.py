"""High-volume cluster -> quiet retest -> volume take-off (14 Dec 2026, Amritpal on Parag Milk Foods: "see when high volume came,
after a few days from that price where high volume came price was made to drop around same price as previous high volume and then
took off from there with high volume, clear accumulation").

Rules (daily NSE bars, same loader / basket / costs as cup_swing_test.py):
  CLUSTER   >= 3 days inside 10 sessions with volume >= 2x the 50-day average (of the day before). ZONE = volume-weighted typical
            price (H+L+C)/3 of those days. One cluster per stock per 40 sessions.
  AWAY      within 60 sessions of the cluster's last day a close >= ZONE x 1.10 (price left the zone upward)
  RETEST    10-60 sessions after the cluster: first day whose low comes within 3% of ZONE (low <= ZONE x 1.03) and whose close holds
            (close >= ZONE x 0.97). Cancelled by any close < ZONE x 0.97 before it.
  QUIET     average volume from the post-cluster peak to the retest day < the 50-day average at the peak (pullback on light volume)
  TRIGGER   within 15 sessions of the retest: an up close (close > previous close, close >= ZONE) on volume >= 2x the 50-day average;
            cancelled by a close < ZONE x 0.95 first. Buy the next open.
  STOP      0.5% under the lowest low from the retest day to the trigger day (risk <= 12%)
  EXITS     E20  close under the 20-day EMA -> next open
            W30  weekly close under the 30-week SMA -> next open (the live Momentum exit)
            ST   Supertrend(10,3) turns red -> next open (the live 9/21 exit)
  Variants  NOQUIET (no light-volume condition), NOVOL (trigger = any up close >= ZONE, no volume), FULL (all rules)
  Control   RANDOM: for every FULL trade, a random liquid stock entered the same day at its open, same % stop, same exit rule.
Basket: Rs 5 L, 1% risk, max 20% a stock, 10 open, 0.3% costs. Stop first when a bar touches both. Newest windows first.
PILOT env = 150 stocks. Survivor list (today's stocks): absolute numbers flattered, the RANDOM control has the same bias."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import cup_swing_test as CS  # noqa: E402
from trend_scan import supertrend  # noqa: E402

EXITS = ("E20", "W30", "ST")
LIQ = (1e7, 50)          # 20-day traded value >= Rs 1 cr, price >= 50
RNG = np.random.default_rng(7)


def prep(x):
    o, h, l, c, v = (x[k].to_numpy(float) for k in ("O", "H", "L", "C", "V")); D = x.index
    v50 = pd.Series(v).rolling(50).mean().shift(1).to_numpy()
    e20 = x.C.ewm(span=20, adjust=False).mean().to_numpy(float)
    sdir, _ = supertrend(h, l, c); sdir = np.asarray(sdir, float)
    wk = D.to_period("W-FRI"); last = np.r_[wk[:-1] != wk[1:], True]
    wc = x.C.groupby(wk).last(); s30 = wc.rolling(30).mean()
    w30 = np.array([s30.get(p, np.nan) for p in wk], float)
    val = (x.C * x.V).rolling(20).mean().to_numpy(float)
    return dict(o=o, h=h, l=l, c=c, v=v, v50=v50, e20=e20, sdir=sdir, wlast=last, w30=w30, val=val, D=D)


def walk(A, j0, stop, xr):
    o, l, c, n = A["o"], A["l"], A["c"], len(A["c"])
    for j in range(j0, n):
        if j > j0 and o[j] <= stop:
            return j, o[j], "stop"
        if l[j] <= stop:
            return j, stop, "stop"
        if j + 1 >= n:
            break
        if xr == "E20" and c[j] < A["e20"][j]:
            return j + 1, o[j + 1], "20 EMA"
        if xr == "W30" and A["wlast"][j] and np.isfinite(A["w30"][j]) and c[j] < A["w30"][j]:
            return j + 1, o[j + 1], "30-week"
        if xr == "ST" and A["sdir"][j] < 0:
            return j + 1, o[j + 1], "supertrend"
    return n - 1, c[n - 1], "open"


def setups(A):
    """yield (variant, trigger index t, zone, stop, cluster size) - one setup per cluster, each variant evaluated."""
    o, h, l, c, v, v50 = A["o"], A["h"], A["l"], A["c"], A["v"], A["v50"]; n = len(c)
    hv = np.isfinite(v50) & (v >= 2 * v50); k = 60
    while k < n - 20:
        w = np.flatnonzero(hv[k - 9:k + 1]) + k - 9
        if len(w) < 3 or not hv[k]:
            k += 1; continue
        tp = (h[w] + l[w] + c[w]) / 3; zone = float((tp * v[w]).sum() / v[w].sum()); ce = k; size = len(w)
        k += 40
        if not (np.isfinite(A["val"][ce]) and A["val"][ce] >= LIQ[0] and c[ce] >= LIQ[1]):
            continue
        away = None
        for j in range(ce + 1, min(n, ce + 61)):
            if c[j] < zone * 0.97:
                break
            if c[j] >= zone * 1.10:
                away = j; break
        if away is None:
            continue
        r = None
        for j in range(away + 1, min(n, ce + 61)):
            if j - ce < 10:
                continue
            if c[j] < zone * 0.97:
                break
            if l[j] <= zone * 1.03 and c[j] >= zone * 0.97:
                r = j; break
        if r is None:
            continue
        pk = away + int(np.argmax(c[away:r + 1]))
        quiet = np.isfinite(v50[pk]) and v[pk:r + 1].mean() < v50[pk]
        for var in ("FULL", "NOQUIET", "NOVOL"):
            if var != "NOQUIET" and not quiet:
                continue
            t = None
            for j in range(r, min(n - 1, r + 16)):
                if c[j] < zone * 0.95:
                    break
                up = c[j] > c[j - 1] and c[j] >= zone
                if up and (var == "NOVOL" or (np.isfinite(v50[j]) and v[j] >= 2 * v50[j])):
                    t = j; break
            if t is None:
                continue
            stop = l[r:t + 1].min() * 0.995
            yield var, t, zone, stop, size


def trades_for(sym, x):
    A = prep(x); D = A["D"]; out = []
    for var, t, zone, stop, size in setups(A):
        j0 = t + 1; e = A["o"][j0]
        if e <= stop or (e - stop) / e > 0.12:
            continue
        for xr in EXITS:
            jx, px, why = walk(A, j0, stop, xr)
            out.append(dict(sym=sym, kind=var, xr=xr, age=size, d=D[j0], dx=D[jx], e=e, stop=stop, x=px, why=why, zone=zone))
    return out


def control(T, PA):
    """random liquid stock entered the same day at its open, same % stop, same exit rule"""
    syms = list(PA); out = []
    for r in T.itertuples():
        pct = (r.e - r.stop) / r.e
        for _ in range(30):
            s = syms[RNG.integers(len(syms))]; A = PA[s]
            j0 = A["D"].searchsorted(r.d)
            if j0 >= len(A["c"]) - 1 or A["D"][j0] != r.d or j0 < 1:
                continue
            if not (np.isfinite(A["val"][j0 - 1]) and A["val"][j0 - 1] >= LIQ[0] and A["c"][j0 - 1] >= LIQ[1]):
                continue
            e = A["o"][j0]; st = e * (1 - pct); jx, px, why = walk(A, j0, st, r.xr)
            out.append(dict(sym=s, kind="RANDOM", xr=r.xr, age=r.age, d=r.d, dx=A["D"][jx], e=e, stop=st, x=px, why=why, zone=np.nan)); break
    return out


def bk(S, C, s0):
    try:
        return CS.basket(S, C, s0)
    except Exception:  # noqa: BLE001
        return dict(cagr=None, dd=None, trades=0)


def main():
    P = CS.AC.load()
    print("R| stocks", len(P), flush=True)
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); C = C[C.notna().mean(axis=1) > 0.3]
    PA = {}; T = []
    for s, x in P.items():
        try:
            PA[s] = prep(x); T += trades_for(s, x)
        except Exception as ex:  # noqa: BLE001
            print("err", s, ex)
    T = pd.DataFrame(T)
    if T.empty:
        print("R| no trades"); return
    T = T[T.d >= "2016-06-01"]
    T = pd.concat([T, pd.DataFrame(control(T[T.kind == "FULL"], PA))], ignore_index=True)
    T["ret"] = T.x / T.e - 1 - CS.COST; T["R"] = (T.x - T.e) / (T.e - T.stop)
    for kind in ("FULL", "RANDOM", "NOQUIET", "NOVOL"):
        for xr in EXITS:
            S = T[(T.kind == kind) & (T.xr == xr)]
            if S.empty:
                continue
            st = CS.tstats(S); b = {w: bk(S, C, s0) for w, s0 in CS.WINDOWS}
            why = S.why.value_counts(normalize=True).mul(100).round().astype(int).to_dict()
            yrs = S.groupby(S.d.dt.year).ret.mean().mul(100).round(1).to_dict()
            print(f"R| {kind:7s} exit {xr:3s} | {st} | exits {why}", flush=True)
            print("R|      " + " | ".join(f"{w}: {v['cagr']}%/yr, fall {v['dd']}%, {v['trades']} trades" for w, v in b.items()), flush=True)
            print("R|      avg % a trade by year (newest first): " + ", ".join(f"{k} {v:+.1f}" for k, v in sorted(yrs.items(), reverse=True)), flush=True)
    F = T[(T.kind == "FULL") & (T.xr == "W30")].sort_values("d")
    print("R| latest FULL setups: " + "; ".join(f"{r.sym} {r.d.date()} in {r.e:.1f} stop {r.stop:.1f} zone {r.zone:.1f} -> {r.why} {r.ret * 100:+.1f}%"
                                               for r in F.tail(12).itertuples()), flush=True)
    pm = T[(T.sym == "PARAGMILK") & (T.xr == "W30")]
    print("R| PARAGMILK: " + ("; ".join(f"{r.kind} {r.d.date()} in {r.e:.1f} zone {r.zone:.1f} {r.why} {r.ret * 100:+.1f}%" for r in pm.itertuples()) or "no setup found"), flush=True)


if __name__ == "__main__":
    main()
