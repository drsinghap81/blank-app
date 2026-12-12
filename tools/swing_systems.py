"""5 Dec 2026 (Amritpal: "Keep structure same, build both with option to turn on live too. I need to see chart of the stocks first to
make a decision. I also should be able to buy live if I find chart clean"). Three NSE systems, evaluated each evening inside ath_scan.py
on the same daily bars, PAPER by default (0% in Systems & allocation = manual buy only; a live tick = automatic buys):

Weekly cup ("Weekly cup", bucket wk)   claude/weekly-daily-cup-closes.md; 13 Dec 2026 retest rule for wide breakouts: 7.6%/yr, worst fall -35% (NSE point-in-time 2016-26; the old 15.6% was not reproduced)
  signal : a completed week closes above the cup rim (cupclose: rim = highest weekly high of 104 weeks, >= 26 weeks old, cup >= 20% deep,
           room to the next older peak >= the cup depth or none above)
  entry  : buy-stop at that week's high + 0.15%, valid the next 5 sessions
  stop   : that week's low - 0.5 x weekly ATR(14)
  exit   : weekly close below the 30-week SMA -> sell next open (or the stop intraday)
Daily cup ("Daily cup", bucket dc)     same doc: 10.9%/yr, worst fall -35%
  signal : a day closes above the cup rim (rim = highest high of 250 days, >= 20 days old, cup >= 15% deep, room rule)
  entry  : buy-stop at that day's high + 0.15%, valid the next 5 sessions
  stop   : that day's low - 1 x ATR(14); skipped when more than 12% under the trigger
  exit   : Supertrend(10,3) turns red on a daily close -> sell next open (or the stop intraday)
2nd landing ("2nd landing", bucket l2) claude/second-landing-support-test.md: +1.58% / +1.20% a trade (2016-22 / 2023-26), ~34 a year
  band   : 20-day SMA of the highs (top) and of the lows (bottom); armed after a close above the top with the 20 SMA rising; a close
           below the bottom resets. Landing = low enters the band, close holds above the bottom, close in the upper half of the bar.
  signal : the 2nd landing since arming, with a higher high after the 1st (above the 20-bar high before it) and a higher low (2nd landing
           low > 1st landing low), on a stock the systems watch that day: Momentum / Cup 9/21 near trigger (ATH month >= 12 months old,
           close up to 15% under its high), 20 sessions after a weekly cup close or 10 after a daily cup close (point in time);
           liquid (Rs 20 cr+/day), close >= Rs 100
  entry  : buy next open (the test bought the landing close)
  stop   : 1% under the 1st landing's low (protective; the test held without a stop)
  exit   : after 10 sessions -> sell next open
Every signal of the last ~12 months is replayed with these rules -> a paper record (status, entry, exit, return)."""
import numpy as np
import pandas as pd

from cupclose import cupclose

SYS = {"wk": "Weekly cup", "dc": "Daily cup", "l2": "2nd landing", "tl": "Weekly trendline"}
BUF = 0.0015
HOLD_L2 = 10
WK_WIDE = 0.12          # 13 Dec 2026: Weekly cup stop more than 12% under the buy -> wait for a retest of the rim instead
WK_RT_DAYS = 50         # retest window: 10 weeks of sessions


def _atr(h, l, c, n=14):
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    return pd.Series(tr).ewm(alpha=1 / n, adjust=False).mean().values


def _supertrend(h, l, c, n=10, m=3.0):
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    atr = np.empty_like(c); atr[0] = tr[0]
    for i in range(1, len(c)):
        atr[i] = atr[i - 1] + (tr[i] - atr[i - 1]) / n
    mid = (h + l) / 2; fu, fl = mid + m * atr, mid - m * atr; d = np.ones(len(c), int)
    for i in range(1, len(c)):
        ub, lb = mid[i] + m * atr[i], mid[i] - m * atr[i]
        fu[i] = ub if (ub < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lb if (lb > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
        d[i] = (-1 if c[i] < fl[i] else 1) if d[i - 1] == 1 else (1 if c[i] > fu[i] else -1)
    return d


def _fill(o, h, i0, n, trig, days=5):
    """first session in (i0, i0+days] whose high reaches the buy-stop -> (index, fill) or (None, None)"""
    for j in range(i0 + 1, min(n, i0 + days + 1)):
        if h[j] >= trig:
            return j, max(o[j], trig)
    return None, None


def _rec(sysk, sig_date, trig, stop, x, j, ent, k_exit, px_exit, why, wait_until=None):
    r = dict(sys=sysk, signal=str(sig_date.date()), trigger=round(float(trig), 2), stop=round(float(stop), 2))
    if j is None:
        r.update(status="wait" if wait_until is not None else "lapsed", valid_until=wait_until)
        return r
    r.update(entry_date=str(x.index[j].date()), entry=round(float(ent), 2))
    if k_exit is None:
        r.update(status=why or "open", ret=round((float(x.Close.iloc[-1]) / ent - 1) * 100, 2))
    else:
        r.update(status="closed", exit_date=str(x.index[k_exit].date()), exit=round(float(px_exit), 2), why=why,
                 ret=round((px_exit / ent - 1) * 100, 2))
    return r


def eval_stock(x, today_i=None, months=12):
    """x: daily OHLCV with Open/High/Low/Close/Volume (split-fixed). Returns {wk: [...], dc: [...], l2: [...]} records whose signal
    is within the last `months` months. A record with status wait / buy next open / open / exit next open is live today."""
    x = x[(x.Close > 0) & (x.High > 0) & (x.Low > 0)]
    n = len(x)
    out = {"wk": [], "dc": [], "l2": [], "tl": []}
    if n < 300:
        return out
    o, h, l, c, v = (x[k].to_numpy(float) for k in ("Open", "High", "Low", "Close", "Volume"))
    val20 = pd.Series(c * v).rolling(20, min_periods=10).mean().to_numpy()
    start = x.index.searchsorted(x.index[-1] - pd.DateOffset(months=months))
    last = n - 1
    def vd(i):                      # the session date i (past) or the weekday it falls on after the last bar (future)
        if i <= last:
            return str(x.index[i].date())
        return str(np.busday_offset(np.datetime64(x.index[last].date()), i - last, roll="forward"))

    # ---------------- weekly cup
    wk = x.index.to_period("W-FRI")
    W = pd.DataFrame({"h": x.High.groupby(wk).max(), "l": x.Low.groupby(wk).min(), "c": x.Close.groupby(wk).last(),
                      "o": x.Open.groupby(wk).first()})
    wend = pd.Series(np.arange(n), index=x.index).groupby(wk).max().to_numpy()      # daily index of each week's last session
    complete = len(W) if x.index[-1].weekday() == 4 else len(W) - 1
    Wh, Wl, Wc = W.h.to_numpy(float), W.l.to_numpy(float), W.c.to_numpy(float)
    watr = _atr(Wh, Wl, Wc); sma30 = pd.Series(Wc).rolling(30, min_periods=30).mean().to_numpy()
    busy = -1
    for w in range(max(110, 0), complete):
        de = wend[w]
        if de < start or de <= busy:
            continue
        if val20[de] < 2e7 or c[de] < 100:
            continue
        r_ = cupclose(Wh[:w + 1], Wc[:w + 1], 104, 26, -0.20)
        if not r_:
            continue
        trig = Wh[w] * (1 + BUF); stop = Wl[w] - 0.5 * watr[w]

        def wk_exit(j, stp):
            for q in range(j, n):
                if l[q] <= stp:
                    return q, (min(o[q], stp) if q > j else stp), "stop"
                wq = int(np.searchsorted(wend, q))
                if wq < complete and wend[wq] == q and q > j and np.isfinite(sma30[wq]) and Wc[wq] < sma30[wq]:
                    if q + 1 <= last:
                        return q + 1, o[q + 1], "weekly close below the 30-week SMA"
                    return None, None, "exit next open"
            return None, None, None

        # 13 Dec 2026 (Amritpal: "If break out candle is that big I would rather wait for retest or ignore" -> "Yes"): when the stop is more
        # than 12% under the buy-stop, don't buy the breakout; wait up to 10 weeks for a retest of the rim (limit buy at rim x 1.02, stop
        # rim - 1 weekly ATR), cancelled by a weekly close under the 30-week SMA. NSE point-in-time 2016-26, 10 positions, 1% risk:
        # 7.6%/yr vs 3.9% for buying every breakout (claude/weekly-cup-wide-stop-retest-test.md).
        if 1 - stop / trig > WK_WIDE:
            rim = float(r_[1]); lim = rim * 1.02; s2 = rim - watr[w]
            if s2 >= lim or 1 - s2 / lim > WK_WIDE:
                continue
            j = ent = None; cancelled = False
            for q in range(de + 1, min(n, de + 1 + WK_RT_DAYS)):
                if l[q] <= lim:
                    j, ent = q, min(o[q], lim); break
                wq = int(np.searchsorted(wend, q))
                if wq < complete and wend[wq] == q and np.isfinite(sma30[wq]) and Wc[wq] < sma30[wq]:
                    cancelled = True; break
            if j is None:
                rec = _rec("wk", x.index[de], lim, s2, x, None, None, None, None, None,
                           wait_until=vd(de + WK_RT_DAYS) if (not cancelled and de + WK_RT_DAYS > last) else None)
                rec.update(retest=True, rim=round(rim, 2), breakout_trigger=round(float(trig), 2))
                out["wk"].append(rec); continue
            k_exit, px, why = wk_exit(j, s2)
            rec = _rec("wk", x.index[de], lim, s2, x, j, ent, k_exit, px, why)
            rec.update(retest=True, rim=round(rim, 2), breakout_trigger=round(float(trig), 2))
            out["wk"].append(rec)
            busy = k_exit if k_exit is not None else n
            continue
        j, ent = _fill(o, h, de, n, trig, 5)
        if j is None:
            out["wk"].append(_rec("wk", x.index[de], trig, stop, x, None, None, None, None, None,
                                  wait_until=vd(de + 5) if de + 5 > last else None))
            continue
        k_exit, px, why = wk_exit(j, stop)
        out["wk"].append(_rec("wk", x.index[de], trig, stop, x, j, ent, k_exit, px, why))
        busy = k_exit if k_exit is not None else n

    # ---------------- weekly trendline (6 Dec 2026, Amritpal: "In all our buys there was an early entry setup, see the trend line in the
    # cups. Can you identify these when trendline breaks and trade?" - tools/research/cup_trendline_break.py, NSE 2016-26, liquid stocks,
    # weekly, above a rising 10-week SMA + volume >= 1.5x: 28 a year, 2R +0.50R (train +0.52 / test +0.46), 10-week SMA trail +7.0% a
    # trade, 66% reached the old high within 60 weeks).
    #   cup   : A = the highest weekly high of 156 weeks (>= 20 weeks old), no higher high since, the low since >= 20% under it
    #   line  : from A's high through the latest confirmed lower pivot high B (3 weeks each side) with every weekly close since A under it
    #   signal: a completed week closes above the line, still under A's high, above a rising 10-week SMA, volume >= 1.5 x 50-week average
    #   entry : next open; stop the lowest low of the last 4 weeks (skipped if more than 20% away)
    #   exit  : a weekly close below the 10-week SMA -> next open (or the stop intraday)
    Wv = x.Volume.groupby(wk).sum().to_numpy(float); sma10 = pd.Series(Wc).rolling(10, min_periods=10).mean().to_numpy()
    vav50 = pd.Series(Wv).rolling(50, min_periods=20).mean().to_numpy()
    piv = np.zeros(len(Wh), bool)
    for q in range(3, complete - 3):
        if Wh[q] == Wh[q - 3:q + 4].max():
            piv[q] = True
    A_ = -1; lines = []; done = set(); busy = -1
    for w in range(160, complete):
        a = w - 156 + int(Wh[w - 156:w - 19].argmax())
        if Wh[a:w].max() > Wh[a]:
            a = -1
        if a != A_:
            A_ = a; lines = []
        if A_ < 0 or Wl[A_:w].min() > 0.80 * Wh[A_]:
            continue
        b = w - 3
        if b > A_ + 3 and piv[b] and Wh[b] < Wh[A_]:
            xs = np.arange(A_ + 1, w)
            if len(xs) and (Wc[A_ + 1:w] <= Wh[A_] + (Wh[b] - Wh[A_]) * (xs - A_) / (b - A_) + 1e-9).all():
                lines.append(b)
        lines = [bb for bb in lines if Wc[w - 1] <= Wh[A_] + (Wh[bb] - Wh[A_]) * (w - 1 - A_) / (bb - A_) + 1e-9]
        if not lines or A_ in done:
            continue
        bb = lines[-1]; Lw = Wh[A_] + (Wh[bb] - Wh[A_]) * (w - A_) / (bb - A_)
        if not (Wc[w] > Lw and Wc[w] < Wh[A_]):
            continue
        done.add(A_); de = wend[w]
        if de < start or de <= busy or val20[de] < 2e7 or c[de] < 100:
            continue
        if not (np.isfinite(sma10[w]) and Wc[w] > sma10[w] and w >= 5 and sma10[w] > sma10[w - 5] and np.isfinite(vav50[w]) and Wv[w] >= 1.5 * vav50[w]):
            continue
        stop = Wl[max(0, w - 3):w + 1].min()
        if not (stop < Wc[w]) or (Wc[w] - stop) / Wc[w] > 0.20:
            continue
        rec = dict(sys="tl", signal=str(x.index[de].date()), trigger=round(float(Wc[w]), 2), stop=round(float(stop), 2),
                   rim=round(float(Wh[A_]), 2), line=round(float(Lw), 2))
        if de + 1 > last:
            rec.update(status="buy next open"); out["tl"].append(rec); continue
        j = de + 1; ent = o[j]; k_exit = px = why = None
        for q in range(j, n):
            if l[q] <= stop:
                k_exit, px, why = q, (min(o[q], stop) if q > j else stop), "stop"; break
            wq = int(np.searchsorted(wend, q))
            if wq < complete and wend[wq] == q and q > j and np.isfinite(sma10[wq]) and Wc[wq] < sma10[wq]:
                if q + 1 <= last:
                    k_exit, px, why = q + 1, o[q + 1], "weekly close below the 10-week SMA"
                else:
                    why = "exit next open"
                break
        rec.update(_rec("tl", x.index[de], Wc[w], stop, x, j, ent, k_exit, px, why))
        out["tl"].append(rec); busy = k_exit if k_exit is not None else n

    # ---------------- daily cup
    atr = _atr(h, l, c); st = _supertrend(h, l, c); busy = -1
    for i in range(max(260, start), n):
        if i <= busy or val20[i] < 2e7 or c[i] < 100:
            continue
        r_ = cupclose(h[:i + 1], c[:i + 1], 250, 20, -0.15)
        if not r_:
            continue
        trig = h[i] * (1 + BUF); stop = l[i] - atr[i]
        if stop < trig * 0.88:
            continue
        j, ent = _fill(o, h, i, n, trig, 5)
        if j is None:
            out["dc"].append(_rec("dc", x.index[i], trig, stop, x, None, None, None, None, None,
                                  wait_until=vd(i + 5) if i + 5 > last else None))
            busy = i + 5
            continue
        k_exit = px = why = None
        for q in range(j, n):
            if l[q] <= stop:
                k_exit, px, why = q, (min(o[q], stop) if q > j else stop), "stop"; break
            if q > j and st[q] < 0:
                if q + 1 <= last:
                    k_exit, px, why = q + 1, o[q + 1], "Supertrend turned red"
                else:
                    why = "exit next open"
                break
        out["dc"].append(_rec("dc", x.index[i], trig, stop, x, j, ent, k_exit, px, why))
        busy = k_exit if k_exit is not None else n

    # ---------------- 2nd landing on the systems' watch lists
    lo0 = max(30, start - 300)
    top = pd.Series(h).rolling(20).mean().to_numpy(); bot = pd.Series(l).rolling(20).mean().to_numpy()
    sm = pd.Series(c).rolling(20).mean().to_numpy(); hh20 = pd.Series(h).rolling(20).max().to_numpy()
    watch = _watch(x, c)
    armed = above = False; k = 0; L1 = None; busy = -1
    for i in range(lo0, n):
        if c[i] < bot[i]:
            armed = above = False; k = 0; L1 = None; continue
        if not armed:
            if c[i] > top[i] and sm[i] > sm[i - 5]:
                armed = above = True; k = 0
            continue
        if c[i] > top[i]:
            above = True
        rng = h[i] - l[i]
        if not (above and l[i] <= top[i] and c[i] >= bot[i] and rng > 0 and c[i] >= l[i] + 0.5 * rng and sm[i] > sm[i - 5]):
            continue
        k += 1; above = False
        if k == 1:
            L1 = (i, l[i], hh20[i - 1]); continue
        if k != 2 or L1 is None or i < start or i <= busy or val20[i] < 2e8 or c[i] < 100 or not watch[i]:
            continue
        mx = h[L1[0] + 1:i].max() if i > L1[0] + 1 else h[i]
        if not (mx > L1[2] and l[i] > L1[1]):
            continue
        stop = L1[1] * 0.99
        rec = dict(sys="l2", signal=str(x.index[i].date()), trigger=round(float(c[i]), 2), stop=round(float(stop), 2),
                   first_landing=str(x.index[L1[0]].date()), watch=watch[i])
        if i == last:
            rec.update(status="buy next open"); out["l2"].append(rec); continue
        j = i + 1; ent = o[j]; k_exit = px = why = None
        for q in range(j, n):
            if l[q] <= stop:
                k_exit, px, why = q, (min(o[q], stop) if q > j else stop), "stop"; break
            if q - j + 1 >= HOLD_L2:
                if q + 1 <= last:
                    k_exit, px, why = q + 1, o[q + 1], f"{HOLD_L2} sessions held"
                else:
                    why = "exit next open"
                break
        rec.update(_rec("l2", x.index[i], c[i], stop, x, j, ent, k_exit, px, why))
        rec["trigger"] = round(float(c[i]), 2)
        out["l2"].append(rec)
        busy = k_exit if k_exit is not None else n
    return out


def _watch(x, c):
    """point-in-time watch list tag per day (same definitions as tools/research/band_landing_shortlists.py):
    'Momentum near trigger' / 'Cup 9/21 near trigger' / 'after weekly cup close' / 'after daily cup close' (or '')."""
    n = len(x); idx = x.index; out = np.array([""] * n, dtype=object)
    mc = x.Close.resample("ME").last(); mh = x.High.resample("ME").max(); best = -1; athm = np.zeros(len(mc), int)
    for m in range(len(mc)):
        if best < 0 or mc.iloc[m] >= mc.iloc[best]:
            best = m
        athm[m] = best
    mpos = np.searchsorted(mc.index.values, idx.values, side="left") - 1
    for i in range(max(0, n - 400), n):
        m = mpos[i]
        if m < 12:
            continue
        a = athm[m]; age = m - a; trig = mh.iloc[a]
        if trig * 0.85 <= c[i] < trig and age >= 12:
            out[i] = "Momentum near trigger" if age >= 24 else "Cup 9/21 near trigger"
    wc = x.Close.resample("W-FRI").last().dropna(); wv = wc.to_numpy(float); pm = -1
    for w in range(1, len(wv)):
        if pm < 0 or wv[w - 1] >= wv[pm]:
            pm = w - 1
        if wv[w] > wv[pm] and w - pm >= 26 and wv[pm:w].min() <= 0.8 * wv[pm]:
            a = idx.searchsorted(wc.index[w], side="right")
            for q in range(a, min(n, a + 20)):
                out[q] = out[q] or "after a weekly cup close"
    pm = -1
    for i in range(1, n):
        if pm < 0 or c[i - 1] >= c[pm]:
            pm = i - 1
        if c[i] > c[pm] and i - pm >= 20 and c[pm:i].min() <= 0.85 * c[pm]:
            for q in range(i + 1, min(n, i + 11)):
                out[q] = out[q] or "after a daily cup close"
    return out


def summary(recs):
    """paper record from replayed signals: closed trades, win %, average %, open count."""
    cl = [r for r in recs if r.get("status") == "closed"]
    live = [r for r in recs if r.get("status") in ("open", "exit next open")]
    return dict(signals=len(recs), filled=len(cl) + len(live), closed=len(cl), open=len(live),
                won=round(100 * sum(1 for r in cl if r["ret"] > 0) / len(cl)) if cl else None,
                avg=round(float(np.mean([r["ret"] for r in cl])), 2) if cl else None,
                total=round(float(np.sum([r["ret"] for r in cl])), 1) if cl else None,
                # 13 Dec 2026: closed-only averages count the quick stop-outs but not the winners still running (Weekly cup 12 m:
                # closed -9.7% a trade, open +16.2%, all +0.5%), so the app shows the record with open trades at today's close
                won_all=round(100 * sum(1 for r in cl + live if r["ret"] > 0) / len(cl + live)) if cl + live else None,
                avg_all=round(float(np.mean([r["ret"] for r in cl + live])), 2) if cl + live else None,
                open_avg=round(float(np.mean([r["ret"] for r in live])), 2) if live else None)
