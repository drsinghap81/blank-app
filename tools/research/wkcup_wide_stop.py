"""13 Dec 2026 (Amritpal: "If break out candle is that big I would rather wait for retest or ignore").
Weekly cup (live rules, tools/swing_systems.py): week closes above the cup rim -> buy-stop at the week high + 0.15% for 5 sessions,
stop = week low - 1/2 weekly ATR, exit next open after a weekly close below the 30-week SMA. Median stop distance in 2026 was 20%.
Variants when the stop would be more than X% under the buy (X = 12 / 15 / 20 / 25%):
  base      : take every trade (live)
  skip      : ignore the wide ones
  retest    : wait up to 10 weeks for price to come back to the rim (daily low <= rim x 1.02) -> limit buy at rim x 1.02 (or the open
              if it opens below); stop = rim - 1 weekly ATR (old rim should now be support); cancelled if a weekly close is under
              the 30-week SMA first; if the stop is still more than X% away the retest is skipped too
  retest_os : same, but the stop stays the original one (week low - 1/2 ATR)
Narrow trades (stop <= X%) are bought as live in every variant. 0.4% costs a round trip. R = return / stop distance; sum R a year
~ a 1%-risk portfolio's return without a slot limit. NSE yfinance list (today's names)."""
import os, sys
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
from cupclose import cupclose  # noqa: E402
from swing_systems import _atr, BUF  # noqa: E402

COST = 0.004; WAIT_W = 10


def walk(o, l, c, j, ent, stop, wend, complete, Wc, sma30, n):
    for q in range(j, n):
        if l[q] <= stop:
            px = min(o[q], stop) if q > j else stop
            return q, px, "stop"
        wq = int(np.searchsorted(wend, q))
        if wq < complete and wend[wq] == q and q > j and np.isfinite(sma30[wq]) and Wc[wq] < sma30[wq]:
            if q + 1 < n:
                return q + 1, o[q + 1], "sma"
            return None, c[-1], "open"
    return None, c[-1], "open"


def trades(x):
    o, h, l, c, v = (x[k].to_numpy(float) for k in ("O", "H", "L", "C", "V")); n = len(c)
    val20 = pd.Series(c * v).rolling(20, min_periods=10).mean().to_numpy()
    wk = x.index.to_period("W-FRI")
    W = pd.DataFrame({"h": x.H.groupby(wk).max(), "l": x.L.groupby(wk).min(), "c": x.C.groupby(wk).last()})
    wend = pd.Series(np.arange(n), index=x.index).groupby(wk).max().to_numpy()
    complete = len(W) if x.index[-1].weekday() == 4 else len(W) - 1
    Wh, Wl, Wc = W.h.to_numpy(float), W.l.to_numpy(float), W.c.to_numpy(float)
    watr = _atr(Wh, Wl, Wc); sma30 = pd.Series(Wc).rolling(30, min_periods=30).mean().to_numpy()
    out = []; busy = -1
    for w in range(110, complete):
        de = wend[w]
        if de <= busy or val20[de] < 2e7 or c[de] < 100 or x.index[de] < pd.Timestamp("2016-06-01"):
            continue
        r_ = cupclose(Wh[:w + 1], Wc[:w + 1], 104, 26, -0.20)
        if not r_:
            continue
        rim = r_[1]; trig = Wh[w] * (1 + BUF); stop = Wl[w] - 0.5 * watr[w]
        j = next((q for q in range(de + 1, min(n, de + 6)) if h[q] >= trig), None)
        if j is None:
            continue
        ent = max(o[j], trig); dist = 1 - stop / ent
        rec = dict(d=x.index[de], dist=dist, rim=rim, de=de, w=w)
        k, px, why = walk(o, l, c, j, ent, stop, wend, complete, Wc, sma30, n)
        rec["base"] = (px / ent - 1 - COST, dist)
        # retest from the session after the fill: wait for a touch of rim x 1.02 within WAIT_W weeks, cancelled by a weekly close
        # under the 30-week SMA
        for nm, keep_os in (("rt", False), ("rto", True)):
            lim = rim * 1.02; res = None
            for q in range(de + 1, min(n, de + 1 + WAIT_W * 5)):
                wq = int(np.searchsorted(wend, q))
                if l[q] <= lim:
                    e2 = min(o[q], lim); s2 = stop if keep_os else rim - watr[w]
                    if s2 >= e2:
                        break
                    k2, p2, _ = walk(o, l, c, q, e2, s2, wend, complete, Wc, sma30, n)
                    res = (p2 / e2 - 1 - COST, 1 - s2 / e2); break
                if wq < complete and wend[wq] == q and np.isfinite(sma30[wq]) and Wc[wq] < sma30[wq]:
                    break
            rec[nm] = res
        out.append(rec)
        busy = k if k is not None else n
    return out


X = AC.load(); R = []
for s, x in X.items():
    try:
        R += [dict(sym=s, **r) for r in trades(x)]
    except Exception as e:  # noqa: BLE001
        pass
print("R| weekly cup fills", len(R))
P = [("2017-22", "2017-01-01", "2023-01-01"), ("2023-26", "2023-01-01", "2027-01-01"), ("last 12m", str((pd.Timestamp.today() - pd.DateOffset(months=12)).date()), "2027-01-01"), ("all", "2016-06-01", "2027-01-01")]


def row(label, T):
    for nm, a, b in P:
        S = [t for t in T if a <= str(t[0].date()) < b]
        yrs = max((min(pd.Timestamp(b), pd.Timestamp.today()) - max(pd.Timestamp(a), pd.Timestamp("2016-06-01"))).days / 365.25, 0.5)
        if not S:
            print(f"R| {label:28s} {nm:8s}: none"); continue
        r = np.array([t[1] for t in S]); d = np.array([t[2] for t in S]); RR = r / d
        print(f"R| {label:28s} {nm:8s}: {len(S)/yrs:5.1f}/yr  won {100*(r>0).mean():3.0f}%  avg {100*r.mean():+6.2f}%  med {100*np.median(r):+6.2f}%  "
              f"stop {100*d.mean():4.1f}%  avgR {RR.mean():+5.2f}  sumR/yr {RR.sum()/yrs:+5.1f}")


row("base (live, all trades)", [(t["d"], *t["base"]) for t in R])
for X_ in (0.12, 0.15, 0.20, 0.25):
    narrow = [(t["d"], *t["base"]) for t in R if t["dist"] <= X_]
    row(f"skip > {int(X_*100)}%", narrow)
    for nm, lab in (("rt", "retest, stop rim-1ATR"), ("rto", "retest, original stop")):
        rt = [(t["d"], *t[nm]) for t in R if t["dist"] > X_ and t[nm] is not None and t[nm][1] <= max(X_, 0.25 if nm == "rto" else X_)]
        row(f"> {int(X_*100)}%: {lab}", narrow + rt)
        row(f"   (retest trades only)", rt)
