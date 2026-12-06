"""Monthly all-time-high momentum scanner (NSE), daily Yahoo data over the full history.

System (backtest 2017-Oct 2026, all NSE incl. delisted: 26.9%/yr, worst fall -30%, 10 stocks equal weight):
  trigger : HIGH of the all-time-high closing month (highest monthly close of all completed months)
  entry   : price trades above the trigger during the month -> buy at the trigger (or the open if it gaps above)
            base >= 24 months since that ATH month (>= 12 months shown as secondary), stock above a RISING 30-week SMA
            (higher than 4 weeks earlier) at the last completed week, >= Rs 2 cr/day traded
  exit    : weekly CLOSE below the 30-week SMA -> sell next open
  size    : risk 2% of capital to the 30-week SMA (shares = 2% x capital / (entry - SMA30)), max 20% of capital per stock
  add     : once, after a completed week whose low is within 3% of the SMA30 but closes above it, when price trades above
            the highest high since entry; same 2% risk to the SMA30, total stock <= 20% of capital
Lists written to data/scan/ath.json:
  breakouts : triggered this month or last month, still open
  near      : within 5% below the trigger, base >= 12 months, above the 30-week SMA
  tracked   : every signal of the last 18 months followed with the exit rule (open / exit next open / exited)
Sector tag (data/scan/sectors.json from tools/sector_state.py): leading / uptrend / mixed / weak for the stock's sector index;
  backtest: breakouts in up-trending sectors won 54% vs 40%, 'weak' sectors 31%, but average returns were not higher -> a tag only.
Charts: data/scan/ath_charts/SYM.json (monthly bars, full history; weekly bars, last 5 years, with the 30-week SMA).
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

SEC, BENCH = None, None
LAST_BAR = [None]
import yfinance as yf
import nse_bhav; nse_bhav.install()  # noqa: E402,E702  20 Nov 2026 (Amritpal: always use bhavcopy): recent NSE sessions from NSE's bhavcopy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from trend_scan import nse_symbols, telegram  # noqa: E402
from cupclose import wd_short  # noqa: E402

# market: NSE (default), US or ASX (python ath_scan.py US). US/ASX added 5 Nov 2026 - same rules, own outputs.
MARKET = (sys.argv[1] if len(sys.argv) > 1 else "NSE").upper()
OUT = "data/scan" if MARKET == "NSE" else f"data/scan/{MARKET.lower()}"
CH = f"{OUT}/ath_charts"
MINVAL = {"NSE": 2e7, "US": 5e6, "ASX": 1e6, "UK": 1e8}[MARKET]          # Rs 2 cr / $5 m / A$1 m a day
UNIT = {"NSE": 1e7, "US": 1e6, "ASX": 1e6, "UK": 1e8}[MARKET]            # value_cr field = traded value in Rs cr / $ m / A$ m
BOARD = {}      # symbol -> main / SME / BSE (NSE run)
MIN_CLOSE = {"NSE": 100.0, "US": 10.0, "ASX": 10.0, "UK": 100.0}[MARKET]   # no penny stocks (30 Oct 2026); US / ASX $30 -> $10 (20 Nov 2026, Amritpal: many ETFs / funds trade $10-30)
MCL_MIN = {"ASX": 1.0}.get(MARKET, MIN_CLOSE)   # 15 Nov 2026: month-close list only goes down to A$1 on the ASX (A$1 m/day still applies)
BASE_MAIN, BASE_MIN = 24, 12
# 25 Nov 2026 (Amritpal on AGARWALEYE: "close above the wick I will prefer"; tools/research/ath_confirm_test.py, NSE 2007-26):
# entries wait for a daily CLOSE - Momentum (base >= 24 m): above the ATH-month high (10-slot CAGR 17.7% vs 12.6%, max DD -32%
# vs -45%); Cup 9/21 (12-23 m): above every earlier intraday high (the wicks) (+8.8% a trade vs +5.7%, DD -12.8% vs -18.5%) -
# then buy the NEXT session only, above that candle's high + 0.15%. 25 Nov 2026 (Amritpal: "Apply it all across"): every market.
CONFIRM = True
CONF_BUF = 0.0015
WKLY = {}                 # 6 Dec 2026: weekly closes of liquid NSE stocks for the top-down alignment (tools/align.py)
SWING = []                # 5 Dec 2026: Weekly cup / Daily cup / 2nd landing systems (tools/swing_systems.py), NSE only
WSHORT, DSHORT = [], []   # 15 Nov 2026: reverse cup closes under a falling 30-week SMA (watch only; shorts lost in tests)
WCLOSE, DCLOSE = [], []   # 15 Nov 2026: week / day CLOSED above the all-time high (cup >= 26 weeks & 20% / >= 20 days & 15%)
WK_MIN, WK_DEP, DY_MIN, DY_DEP, WK_K, DY_K = 26, -0.20, 20, -0.15, 104, 250
# 26 Nov 2026 (Amritpal: "make a basket of such long cups daily, weekly, monthly to watch and give me the option to trade"):
# long cups only - (window bars, min age bars, max depth, near %, breakout within bars, trading days a bar)
CUPW = []
CUPW_RULES = {"D": (250, 120, -0.15, 0.05, 3, 1), "W": (104, 52, -0.20, 0.07, 2, 5), "M": (10_000, 24, -0.25, 0.10, 1, 21)}


def cup_state(H, L, C, K, B, D, near, recent):
    """completed bars -> a long-cup row: 'breakout' (first close above the rim within `recent` bars and the breakout candle's
    low not broken since: buy above that candle's high + 0.15%, stop under its low) or 'near' (close within `near` below the
    rim). Room to the next older peak must be at least the cup depth (or none above = all-time high)."""
    n = len(C)

    def room_ok(i, a, dep, lvl=None):
        lvl = C[i] if lvl is None else lvl                  # near a rim: room is measured from the rim, not today's close
        above = np.flatnonzero(H[:a] > lvl)
        if not len(above):
            return True, None
        j = int(above[-1]); res = float(np.nanmax(H[max(0, j - B):min(a, j + B + 1)]))
        return res / lvl - 1 >= -dep, res
    for back in range(recent):
        i = n - 1 - back
        if i < B + 3:
            break
        lo = max(0, i - K); a = lo + int(np.nanargmax(H[lo:i])); rim = float(H[a]); age = i - a
        if C[i] > rim and C[i - 1] <= rim and age >= B:
            dep = float(np.nanmin(C[a + 1:i]) / rim - 1)
            if dep > D or (i + 1 < n and np.nanmin(L[i + 1:n]) < L[i]):
                break
            ok, res = room_ok(i, a, dep)
            if not ok:
                break
            return dict(status="breakout", bars_ago=back, rim=rim, a=a, i=i, age=age, depth=dep, trigger=float(H[i]) * 1.0015, stop=float(L[i]), resistance=res)
    i = n - 1
    if i < B + 3:
        return None
    lo = max(0, i - K); a = lo + int(np.nanargmax(H[lo:i])); rim = float(H[a]); age = i - a
    if not (C[i] < rim and C[i] >= rim * (1 - near) and age >= B):
        return None
    dep = float(np.nanmin(C[a + 1:i + 1]) / rim - 1)
    if dep > D:
        return None
    ok, res = room_ok(i, a, dep, rim)
    return dict(status="near", bars_ago=0, rim=rim, a=a, i=i, age=age, depth=dep, trigger=rim * 1.0015, stop=None, resistance=res) if ok else None
MCLOSE = []   # month-end list (15 Nov 2026): last completed month CLOSED above the old all-time closing high
NEAR = 0.05


def clean(o):
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if not np.isfinite(o) else round(float(o), 4)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (pd.Timestamp, datetime)):
        return str(o.date())
    return o


def add_state(x, W, Wc, dt, w_entry, exit_dt):
    """One add: after a completed week whose LOW is within 3% of the 30-week SMA (or below) but CLOSES at/above it,
    buy when price trades above the highest high since entry. Returns the add status for the app."""
    end = exit_dt if exit_dt is not None else x.index[-1] + pd.Timedelta(days=1)
    tested_week = None
    for wk_, r in Wc[Wc.index > w_entry].iterrows():
        if wk_.end_time >= end:
            break
        if np.isfinite(r.sma) and r.l <= r.sma * 1.03 and r.c >= r.sma:
            tested_week = wk_
            break
    if tested_week is None:
        return dict(add_status="none", add_level=None, add_date=None, add_price=None, add_sma=None, test_week=None)
    since = x[(x.index >= dt) & (x.index <= tested_week.end_time)]
    hh = float(since.High.max())
    after = x[(x.index > tested_week.end_time) & (x.index < end)]
    for d_, r in after.iterrows():
        if r.High > hh:
            sm = W.sma.shift(1).loc[d_.to_period("W-FRI")]
            return dict(add_status="added", add_level=hh, add_date=d_, add_price=float(max(r.Open, hh)),
                        add_sma=float(sm) if np.isfinite(sm) else None, test_week=str(tested_week.end_time.date()))
    return dict(add_status="armed", add_level=hh, add_date=None, add_price=None, add_sma=None,
                test_week=str(tested_week.end_time.date()))


def cup_quality(x, athm, upto, trig):
    """2 Dec 2026 (Amritpal: "I need perfect cups long term or a cup and handle"; tools/research/clean_cup_test.py, NSE 2007-26):
    base = after the ATH month up to the first close above the trigger (or up to `upto`).
      cup_clean  : no intraday high above the trigger inside the base (the price never poked above the old high first)
      cup_shape  : the base's lowest low 15-60% under the trigger, sitting in the middle 20-80% of the base
      cup_handle : in the 60 sessions before the breakout the price came back to >= 90% of the trigger, then pulled back 4-15% over
                   5-50 sessions, staying in the upper half of the cup
    Test: Momentum with a handle 2007+ +16.1%/yr, worst fall -8.7% (all Momentum +16.5%, -25.7%); clean setups did best in the last
    2 years (+24.4%/yr -14% vs +15.8% -24%). Used to RANK buys (handle / clean first); nothing is blocked."""
    try:
        if not athm or trig is None or not np.isfinite(trig):
            return {}
        start = pd.Period(str(athm), "M").end_time
        w = x[(x.index > start) & (x.index < upto)]
        if len(w) < 20:
            return {}
        above = w.index[w.Close > trig]
        sig = above[0] if len(above) else upto
        b = w[w.index < sig]
        if len(b) < 20:
            return {}
        lo = float(b.Low.min()); depth = 1 - lo / trig; pos = int(np.argmin(b.Low.values)) / max(1, len(b) - 1)
        t = b.iloc[-60:]; hnd = False
        if len(t) >= 10:
            z = t.iloc[:-3] if len(t) > 13 else t
            ri = int(np.argmax(z.High.values)); rh = float(z.High.values[ri]); after = t.iloc[ri + 1:]
            if rh >= 0.90 * trig and 5 <= len(after) <= 50:
                hl = float(after.Low.min()); hd = 1 - hl / rh
                hnd = bool(0.04 <= hd <= 0.15 and hl > trig - (trig - lo) / 2)
        return dict(cup_clean=bool(not (b.High > trig * 1.001).any()), cup_shape=bool(0.15 <= depth <= 0.60 and 0.2 <= pos <= 0.8),
                    cup_handle=hnd, cup_depth=round(depth * 100, 1))
    except Exception:  # noqa: BLE001
        return {}


def analyse(sym, x, today, lookback_days=550):
    """x: daily OHLCV (DatetimeIndex). Returns (events, near_row or None, chart dict) ."""
    from session import drop_partial
    x = drop_partial(x.dropna(subset=["Close"]), MARKET)
    x = x[(x.Close > 0) & (x.High > 0)]
    if len(x) < 300:
        return [], None, None
    if MARKET == "NSE":   # Yahoo NSE history misses some splits; US/ASX history is adjusted (and big gaps are real there)
        from adjust import fix_gaps
        o_, h_, l_, c_, v_ = fix_gaps(x.Open, x.High, x.Low, x.Close, x.Volume)
        x = pd.DataFrame({"Open": o_, "High": h_, "Low": l_, "Close": c_, "Volume": v_}, index=x.index)
    val20 = (x.Close * x.Volume).rolling(20, min_periods=10).mean()
    mon = x.index.to_period("M")
    M = pd.DataFrame({"o": x.Open.groupby(mon).first(), "h": x.High.groupby(mon).max(), "l": x.Low.groupby(mon).min(),
                      "c": x.Close.groupby(mon).last()})
    cur_m = mon[-1]
    done = M.index < cur_m                               # completed months
    best = M.c.where(done).cummax()
    isb = (M.c >= best) & done
    k = pd.Series(np.arange(len(M)), index=M.index)
    trig_m = M.h.where(isb).ffill().shift(1)             # trigger valid during each month (completed months only)
    athk = k.where(isb).ffill().shift(1)
    age_m = k - athk
    hist_ok = athk >= 3                                  # ATH month not in the first months of Yahoo history
    runmin = M.c.groupby(isb.cumsum()).cummin()
    depth_m = runmin.shift(1) / best.shift(1) - 1
    ath_month = pd.Series(M.index.astype(str), index=M.index).where(isb).ffill().shift(1)
    # weekly bars + SMA30 (last week may be partial)
    wk = x.index.to_period("W-FRI")
    W = pd.DataFrame({"o": x.Open.groupby(wk).first(), "h": x.High.groupby(wk).max(), "l": x.Low.groupby(wk).min(),
                      "c": x.Close.groupby(wk).last()})
    W["sma"] = W.c.rolling(30, min_periods=30).mean()
    last_complete = W.index[-1] if x.index[-1].weekday() == 4 or (today - x.index[-1].date()).days >= 3 else W.index[-2]
    Wc = W.loc[:last_complete]
    # last completed week: close above SMA30 AND the SMA30 higher than 4 weeks earlier (rising)
    above_prev = ((W.c > W.sma) & (W.sma > W.sma.shift(4))).shift(1)
    # daily mapping
    d = pd.DataFrame({"o": x.Open, "h": x.High, "c": x.Close, "val": val20.values}, index=x.index)
    d["trig"] = trig_m.reindex(mon).values
    d["age"] = age_m.reindex(mon).values
    d["hist_ok"] = hist_ok.reindex(mon).values
    d["depth"] = depth_m.reindex(mon).values
    d["ath_month"] = ath_month.reindex(mon).values
    d["above"] = above_prev.reindex(wk).values
    d["mon"] = mon
    cross = (d.h > d.trig) & (d.hist_ok == True)  # noqa: E712
    first = cross & (cross.groupby(d.mon).cumsum() == 1)
    ev = d[first & (d.above == True) & (d.val >= MINVAL) & (d.age >= BASE_MIN)]  # noqa: E712
    sig = [(dt, max(r.o, r.trig), r.trig, r.age, r.ath_month, "high") for dt, r in ev.iterrows()]
    pending = None
    if CONFIRM:   # 25 Nov 2026: daily-close confirmation, then the next session above that candle's high + 0.15%
        wick = x.High.cummax().shift(1)
        ctx = (d.hist_ok == True) & (d.above == True) & (d.val >= MINVAL) & (d.age >= BASE_MIN) & d.trig.notna()  # noqa: E712
        d["lvl"] = np.where(d.age >= BASE_MAIN, d.trig, np.maximum(d.trig, wick.values))
        cv = (ctx & (d.c > d.lvl)).to_numpy(); ctxv = ctx.to_numpy(); hv = d.h.to_numpy(); ov = d.o.to_numpy()
        amv = d.ath_month.astype(str).to_numpy(); used = set(); sig = []; idx = d.index
        for i in np.where(cv)[0]:
            if i + 1 >= len(idx) or amv[i] in used:
                continue
            j = i + 1; lv = hv[i] * (1 + CONF_BUF)
            if ctxv[j] and amv[j] == amv[i] and hv[j] > lv:
                used.add(amv[i])
                sig.append((idx[j], max(ov[j], lv), float(d.lvl.iloc[i]), d.age.iloc[j], d.ath_month.iloc[j], "wick close" if d.age.iloc[i] < BASE_MAIN else "close confirm"))
        i = len(idx) - 1
        if cv[i] and amv[i] not in used:
            # 26 Nov 2026 (Amritpal: "breakout candle volume should be extraordinary"): the confirm candle's volume / the 50 sessions before
            vv_ = x.Volume.to_numpy(float); v50_ = float(np.nanmean(vv_[max(0, i - 50):i])) if i >= 20 else float("nan")
            pending = dict(level=float(d.lvl.iloc[i]), high=float(hv[i]), buy_above=round(float(hv[i]) * (1 + CONF_BUF), 2), close=float(d.c.iloc[i]),
                           age=int(d.age.iloc[i]), ath_month=d.ath_month.iloc[i], depth=d.depth.iloc[i], trig=float(d.trig.iloc[i]),
                           vol_x=round(float(vv_[i]) / v50_, 2) if np.isfinite(v50_) and v50_ > 0 else None)
    # close breakout (5 Nov 2026): a completed month CLOSES above the old ATH close without trading above the trigger
    # (the old ATH month had a long upper wick) after a base >= BASE_MIN -> buy the next month's first open.
    # NSE 2017-26 backtest at 1% risk: 16.0-17.3%/yr vs 14.8-15.4% without (132 extra trades, avg +16.6%).
    cbrk = isb & done & (M.h <= trig_m) & (age_m >= BASE_MIN) & (hist_ok == True)  # noqa: E712
    for m_ in M.index[cbrk.fillna(False).values]:
        nxt = d[d.mon == m_ + 1]
        if not len(nxt):
            continue
        dt = nxt.index[0]; r = nxt.iloc[0]
        if r.above == True and r.val >= MINVAL:  # noqa: E712
            sig.append((dt, r.o, float(M.c.loc[m_]), float(age_m.loc[m_]), str(ath_month.loc[m_]), "close"))
    if lookback_days:
        sig = [x_ for x_ in sig if x_[0] >= pd.Timestamp(today) - pd.Timedelta(days=lookback_days)]
    sig.sort(key=lambda x_: x_[0])
    # Trend Following 9/21 (9 Nov 2026): cup 12-24 m breakouts are traded with a daily EMA 9/21 exit instead of the
    # 30-week SMA. Initial stop = EMA21 on the day before entry (at least 4% under the entry); exit = first daily close
    # with EMA9 below EMA21 -> sell next open. NSE 2017-26: 10.5%/yr alone, worst fall -15.6%; with Momentum in one account
    # see tools/trade_plan.py.
    e9 = x.Close.ewm(span=9, adjust=False, min_periods=21).mean(); e21 = x.Close.ewm(span=21, adjust=False, min_periods=21).mean()
    below = e9 < e21

    def tf_state(dt, entry):
        prev = e21[e21.index < dt]
        s0 = float(prev.iloc[-1]) if len(prev) and np.isfinite(prev.iloc[-1]) else entry * 0.96
        s0 = min(s0, entry * 0.96)
        hit = below[(below.index >= dt) & below]
        if len(hit):
            nx = x[x.index > hit.index[0]]
            if len(nx):
                return dict(tf_status="exited", tf_exit_date=nx.index[0], tf_exit_price=float(nx.Open.iloc[0]), tf_stop0=s0)
            return dict(tf_status="exit next open", tf_exit_date=None, tf_exit_price=None, tf_stop0=s0)
        return dict(tf_status="open", tf_exit_date=None, tf_exit_price=None, tf_stop0=s0)
    events = []
    busy = None
    for dt, entry, trig_v, age_v, athm_v, kind in sig:
        if busy is not None and dt <= busy:
            continue
        r = pd.Series(dict(trig=trig_v, age=age_v, ath_month=athm_v, depth=d.depth.loc[dt], val=d.val.loc[dt]))
        w_entry = dt.to_period("W-FRI")
        after = Wc[(Wc.index >= w_entry)]
        brk = after[after.c < after.sma]
        if len(brk):
            ex_w = brk.index[0]
            nxt = x[x.index.to_period("W-FRI") > ex_w]
            if len(nxt):
                status, exit_px, exit_dt = "exited", float(nxt.Open.iloc[0]), nxt.index[0]
            else:
                status, exit_px, exit_dt = "exit next open", None, None
        else:
            status, exit_px, exit_dt = "open", None, None
        last = float(x.Close.iloc[-1])
        ret = (exit_px if exit_px else last) / entry - 1
        sma_entry = float(W.sma.shift(1).loc[w_entry]) if np.isfinite(W.sma.shift(1).loc[w_entry]) else None
        add = add_state(x, W, Wc, dt, w_entry, exit_dt)
        busy = exit_dt if exit_dt is not None else x.index[-1] + pd.Timedelta(days=1)
        events.append(dict(symbol=sym, date=dt, entry=entry, trigger=r.trig, ath_month=r.ath_month, base_months=int(r.age), kind=kind,
                           depth=r.depth, status=status, exit_date=exit_dt, exit_price=exit_px, close=last,
                           ret=ret, peak=float(x.Close[x.index >= dt].max() / entry - 1),
                           weeks=int(((exit_dt or x.index[-1]) - dt).days / 7), main=bool(r.age >= BASE_MAIN),
                           sma_entry=sma_entry, **add, **(tf_state(dt, entry) if r.age < BASE_MAIN else {}),
                           ema9=float(e9.iloc[-1]) if np.isfinite(e9.iloc[-1]) else None,
                           ema21=float(e21.iloc[-1]) if np.isfinite(e21.iloc[-1]) else None,
                           sma30=float(W.sma.loc[last_complete]) if np.isfinite(W.sma.loc[last_complete]) else None,
                           value_cr=float(r.val) / UNIT, **cup_quality(x, r.ath_month, dt, float(r.trig))))
    # near trigger (current month, not crossed yet)
    near = None
    t_now = d.trig.iloc[-1]
    if np.isfinite(t_now) and d.hist_ok.iloc[-1] and not cross[d.mon == cur_m].any():
        c = float(x.Close.iloc[-1])
        lastw = W.loc[last_complete]
        sma4 = W.sma.shift(4).loc[last_complete]
        best_c = float(best.iloc[-2]) if len(best) > 1 and np.isfinite(best.iloc[-2]) else np.nan   # old ATH close
        close_near = np.isfinite(best_c) and c < best_c and c >= (1 - NEAR) * best_c and c < (1 - NEAR) * t_now
        if close_near and d.age.iloc[-1] >= BASE_MIN and np.isfinite(lastw.sma) and lastw.c > lastw.sma \
                and np.isfinite(sma4) and lastw.sma > sma4 and val20.iloc[-1] >= MINVAL:
            # within 5% of the old ATH CLOSE (trigger is a far-away wick high): a month close above it is the signal
            near = dict(symbol=sym, trigger=best_c, close=c, gap_pct=(best_c / c - 1) * 100, ath_month=d.ath_month.iloc[-1],
                        base_months=int(d.age.iloc[-1]), depth=d.depth.iloc[-1], sma30=float(lastw.sma), kind="close",
                        wick_high=float(t_now), main=bool(d.age.iloc[-1] >= BASE_MAIN), value_cr=float(val20.iloc[-1]) / UNIT,
                        ema21=float(e21.iloc[-1]) if np.isfinite(e21.iloc[-1]) else None, ema9=float(e9.iloc[-1]) if np.isfinite(e9.iloc[-1]) else None)
        elif c >= (1 - NEAR) * t_now and d.age.iloc[-1] >= BASE_MIN and np.isfinite(lastw.sma) and lastw.c > lastw.sma \
                and np.isfinite(sma4) and lastw.sma > sma4 \
                and val20.iloc[-1] >= MINVAL:
            near = dict(symbol=sym, trigger=t_now, close=c, gap_pct=(t_now / c - 1) * 100, ath_month=d.ath_month.iloc[-1],
                        base_months=int(d.age.iloc[-1]), depth=d.depth.iloc[-1], sma30=float(lastw.sma), kind="high",
                        main=bool(d.age.iloc[-1] >= BASE_MAIN), value_cr=float(val20.iloc[-1]) / UNIT,
                        ema21=float(e21.iloc[-1]) if np.isfinite(e21.iloc[-1]) else None, ema9=float(e9.iloc[-1]) if np.isfinite(e9.iloc[-1]) else None)
    if CONFIRM:
        lastw_ = W.loc[last_complete]
        common = dict(sma30=float(lastw_.sma) if np.isfinite(lastw_.sma) else None, value_cr=float(val20.iloc[-1]) / UNIT,
                      ema21=float(e21.iloc[-1]) if np.isfinite(e21.iloc[-1]) else None, ema9=float(e9.iloc[-1]) if np.isfinite(e9.iloc[-1]) else None)
        in_trade = any(e_["status"] != "exited" for e_ in events)
        if pending and not in_trade:
            near = dict(symbol=sym, kind="confirm", trigger=pending["buy_above"], level=pending["level"], candle_high=pending["high"],
                        close=pending["close"], gap_pct=(pending["buy_above"] / pending["close"] - 1) * 100, ath_month=pending["ath_month"],
                        base_months=pending["age"], depth=pending["depth"], main=bool(pending["age"] >= BASE_MAIN), ath_high=pending["trig"],
                        vol_x=pending.get("vol_x"), **common)
        elif near and near.get("kind") == "high":
            lvl_now = float(d.lvl.iloc[-1]) if np.isfinite(d.lvl.iloc[-1]) else float(near["trigger"])
            near = dict(near, kind="wait", level=lvl_now, ath_high=float(near["trigger"]), trigger=lvl_now,
                        gap_pct=(lvl_now / float(near["close"]) - 1) * 100)
        elif not near and not in_trade and np.isfinite(d.lvl.iloc[-1]) and bool(ctx.iloc[-1]):
            c_ = float(x.Close.iloc[-1]); lvl_now = float(d.lvl.iloc[-1])
            if (1 - NEAR) * lvl_now <= c_ <= lvl_now:      # traded above the trigger but no confirming close yet (e.g. AGARWALEYE 25 Nov)
                near = dict(symbol=sym, kind="wait", trigger=lvl_now, level=lvl_now, ath_high=float(d.trig.iloc[-1]), close=c_,
                            gap_pct=(lvl_now / c_ - 1) * 100, ath_month=d.ath_month.iloc[-1], base_months=int(d.age.iloc[-1]),
                            depth=d.depth.iloc[-1], main=bool(d.age.iloc[-1] >= BASE_MAIN), **common)
    if near:
        near.update(cup_quality(x, near.get("ath_month"), x.index[-1] + pd.Timedelta(days=1), float(near.get("ath_high") or near.get("trigger") or np.nan)))
    # month-end close list (15 Nov 2026): the last COMPLETED month closed above the old all-time closing high after a base
    # >= BASE_MIN months. Long cup = base >= 36 m and a fall of >= 30% inside the base. NSE 2017-26 (buy next month's open,
    # weekly SMA30 exit, 10 stocks): base >= 24 m 26.7%/yr -40% (equal wt) / 21.4% -39% (2% risk); long cups 24.4% -27% /
    # 25.3% -29%; the live intramonth cross: 26.1% -32% / 29.1% -26%.
    mcl = None
    # 15 Nov 2026 (Amritpal): the ATH level is the all-time HIGH price (wicks included), as on TradingView. The list = the last
    # completed month CLOSED above the highest price of all earlier months, after a base >= BASE_MIN months since that high.
    lm_ = M.index[np.asarray(done)][-1] if np.asarray(done).any() else None
    if lm_ is not None and lm_ == pd.Timestamp(today).to_period("M") - 1:
        i_ = M.index.get_loc(lm_); prior = M.iloc[:i_]
        if len(prior) >= 13 and float(M.c.loc[lm_]) > float(prior.h.max()):
            a_ = int(np.argmax(prior.h.to_numpy())); old_h = float(prior.h.iloc[a_]); base_ = int(i_ - a_)
            dm = d[d.mon == lm_]; v_me = float(dm.val.iloc[-1]) if len(dm) else np.nan
            if base_ >= BASE_MIN and a_ >= 3 and np.isfinite(v_me) and v_me >= MINVAL:
                wme = W[W.index.end_time.normalize() <= dm.index[-1]]
                sm_ = float(wme.sma.iloc[-1]) if len(wme) and np.isfinite(wme.sma.iloc[-1]) else None
                sm4 = float(wme.sma.iloc[-5]) if len(wme) > 5 and np.isfinite(wme.sma.iloc[-5]) else None
                seg = prior.c.iloc[a_ + 1:]; dep_ = float(seg.min() / old_h - 1) if len(seg) else None
                mcl = dict(symbol=sym, month=str(lm_), close_m=float(M.c.loc[lm_]), old_ath=old_h, ath_month=str(prior.index[a_]),
                           above_pct=(float(M.c.loc[lm_]) / old_h - 1) * 100, base_months=base_, depth=dep_, high_m=float(M.h.loc[lm_]),
                           long_cup=bool(base_ >= 36 and dep_ is not None and dep_ <= -0.30), main=bool(base_ >= BASE_MAIN),
                           sma30=sm_, sma_rising=bool(sm_ is not None and sm4 is not None and sm_ > sm4 and float(wme.c.iloc[-1]) > sm_),
                           close=float(x.Close.iloc[-1]), since_pct=(float(x.Close.iloc[-1]) / float(M.c.loc[lm_]) - 1) * 100,
                           value_cr=v_me / UNIT)
                MCLOSE.append(mcl)
    # 15 Nov 2026: weekly and daily cup closes. Rim = highest high of the last WK_K weeks / DY_K days (excluding the signal bar),
    # at least WK_MIN / DY_MIN bars old; cup depth = lowest close since the rim; next resistance = highest high BEFORE the rim.
    # Kept when the room to that resistance is at least the cup depth (Amritpal), or the rim is the all-time high.
    # NSE 2017-26 at 1% risk + add: weekly 9.0%/yr -26% (equal weight 20.4% -34%); daily (ATH cups) 12.7% -35%;
    # live monthly cross 21.5% -20%. Watch lists only.
    lists = mcl is not None

    def cupclose(hh, cc, K, B, D):
        n_ = len(hh)
        if n_ < B + 3:
            return None
        lo = max(0, n_ - 1 - K); win = hh[lo:n_ - 1]
        a_ = lo + int(np.nanargmax(win)); rim = float(hh[a_]); age = n_ - 1 - a_
        if not (cc[-1] > rim and age >= B):
            return None
        seg = cc[a_ + 1:n_ - 1]; dep = float(np.nanmin(seg) / rim - 1) if len(seg) else 0.0
        if dep > D:
            return None
        # next resistance = the nearest older peak above today's close: walk back from the rim to the first bar trading above
        # the close, then take the local peak around it (+/- B bars). None = nothing older above the close.
        res = None; c_ = float(cc[-1]); above = np.flatnonzero(hh[:a_] > c_)
        if len(above):
            j = int(above[-1]); lo_, hi_ = max(0, j - B), min(a_, j + B + 1)
            res = float(np.nanmax(hh[lo_:hi_]))
        room = (res / cc[-1] - 1) if res else None
        if room is not None and room < -dep:
            return None
        return a_, rim, age, dep, res, room
    try:
        Wc = W.loc[:last_complete]
        r_ = cupclose(Wc.h.to_numpy(float), Wc.c.to_numpy(float), WK_K, WK_MIN, WK_DEP)
        wend = Wc.index[-1].end_time.normalize(); vw = val20.loc[:wend]
        if r_ and len(vw) and float(vw.iloc[-1]) >= MINVAL:
            a_, rim, age, dep, res, room = r_; lw = Wc.iloc[-1]
            sm = float(lw.sma) if np.isfinite(lw.sma) else None; sm4 = W.sma.shift(4).loc[Wc.index[-1]]
            WCLOSE.append(dict(symbol=sym, kind="W", period=str(Wc.index[-1].end_time.date()), close_p=float(lw.c), high_p=float(lw.h), old_ath=rim,
                               ath_date=str(Wc.index[a_].end_time.date()), base=int(age), depth=round(dep, 4), above_pct=(float(lw.c) / rim - 1) * 100,
                               resistance=res, room_pct=None if room is None else round(room * 100, 2), ath=res is None,
                               long_cup=bool(age >= 52 and dep <= -0.30), sma_rising=bool(sm is not None and np.isfinite(sm4) and sm > sm4 and float(lw.c) > sm),
                               close=float(x.Close.iloc[-1]), value_cr=float(vw.iloc[-1]) / UNIT, first=str(x.index[0].date())))
            lists = True
        r_ = cupclose(x.High.to_numpy(float), x.Close.to_numpy(float), DY_K, DY_MIN, DY_DEP)
        if r_ and float(val20.iloc[-1]) >= MINVAL:
            a_, rim, age, dep, res, room = r_; cc = float(x.Close.iloc[-1])
            sm = W.sma.loc[last_complete]; sm4 = W.sma.shift(4).loc[last_complete]
            DCLOSE.append(dict(symbol=sym, kind="D", period=str(x.index[-1].date()), close_p=cc, high_p=float(x.High.iloc[-1]), old_ath=rim,
                               ath_date=str(x.index[a_].date()), base=int(age), depth=round(dep, 4), above_pct=(cc / rim - 1) * 100,
                               resistance=res, room_pct=None if room is None else round(room * 100, 2), ath=res is None,
                               long_cup=bool(age >= 120 and dep <= -0.30), sma_rising=bool(np.isfinite(sm) and np.isfinite(sm4) and sm > sm4 and float(Wc.c.iloc[-1]) > sm),
                               close=cc, value_cr=float(val20.iloc[-1]) / UNIT, first=str(x.index[0].date())))
            lists = True
        if float(val20.iloc[-1]) >= MINVAL:
            ws_, ds_ = wd_short(x.loc[:x.index[-1]])
            for z_, L_ in ((ws_, WSHORT), (ds_, DSHORT)):
                if z_:
                    L_.append(dict(symbol=sym, close=float(x.Close.iloc[-1]), value_cr=float(val20.iloc[-1]) / UNIT, first=str(x.index[0].date()), **z_))
                    lists = True
    except Exception as e:  # noqa: BLE001
        print("w/d close fail", sym, str(e)[:60])
    try:
        if float(val20.iloc[-1]) >= MINVAL and float(x.Close.iloc[-1]) >= MIN_CLOSE:
            Md = M[done]
            # 28 Nov 2026 (Amritpal: "a watch on cup closes breaking high with 9/21 momentum"): daily EMA 9 above EMA 21 now, and
            # how many sessions since it crossed up (watch-list information; the 9/21 exit is what the cup basket test used)
            _e9 = x.Close.ewm(span=9, adjust=False).mean().to_numpy(float); _e21 = x.Close.ewm(span=21, adjust=False).mean().to_numpy(float)
            m921 = bool(_e9[-1] > _e21[-1]); m921_days = None
            if m921:
                _dn = np.flatnonzero(_e9 <= _e21)
                m921_days = int(len(_e9) - 1 - _dn[-1]) if len(_dn) else None
            for tf, (H_, L_, C_, idx) in (("D", (x.High.to_numpy(float), x.Low.to_numpy(float), x.Close.to_numpy(float), [str(d.date()) for d in x.index])),
                                         ("W", (Wc.h.to_numpy(float), Wc.l.to_numpy(float), Wc.c.to_numpy(float), [str(p.end_time.date()) for p in Wc.index])),
                                         ("M", (Md.h.to_numpy(float), Md.l.to_numpy(float), Md.c.to_numpy(float), [str(p) for p in Md.index]))):
                K_, B_, D_, nr, rc, td = CUPW_RULES[tf]
                z = cup_state(H_, L_, C_, K_, B_, D_, nr, rc)
                if not z:
                    continue
                cl = float(x.Close.iloc[-1])
                CUPW.append(dict(symbol=sym, tf=tf, status=z["status"], long_cup=True, bars_ago=z["bars_ago"], cup_bars=int(z["age"]), cup_days=int(z["age"] * td),
                                 e921=m921, e921_days=m921_days,
                                 depth=round(z["depth"], 4), rim=round(z["rim"], 2), rim_date=idx[z["a"]], signal=idx[z["i"]],
                                 trigger=round(z["trigger"], 2), stop=round(z["stop"], 2) if z["stop"] else None,
                                 risk_pct=round((1 - z["stop"] / z["trigger"]) * 100, 1) if z["stop"] else None,
                                 to_trigger_pct=round((z["trigger"] / cl - 1) * 100, 1), resistance=z["resistance"], ath=z["resistance"] is None,
                                 close=cl, value_cr=float(val20.iloc[-1]) / UNIT))
                lists = True
    except Exception as e:  # noqa: BLE001
        print("cup watch fail", sym, str(e)[:60])
    Mc = M.tail(240); Wt = W.tail(260)
    chart = dict(m=dict(t=[str(p) for p in Mc.index], o=Mc.o.round(2).tolist(), h=Mc.h.round(2).tolist(),
                        l=Mc.l.round(2).tolist(), c=Mc.c.round(2).tolist()),
                 w=dict(t=[str(p.end_time.date()) for p in Wt.index], o=Wt.o.round(2).tolist(), h=Wt.h.round(2).tolist(),
                        l=Wt.l.round(2).tolist(), c=Wt.c.round(2).tolist(), sma=Wt.sma.round(2).tolist()),
                 trigger=float(t_now) if np.isfinite(t_now) else None, ath_month=d.ath_month.iloc[-1])
    if lists:
        chart["mclose"] = True
    return events, near, chart


def write_swing(asof, vals):
    """5 Dec 2026: data/scan/swing_systems.json - today's signals (buy-stop waiting / buy next open), the sells due (exit next open),
    and the paper record of every replayed signal in the last 12 months, per system (tools/swing_systems.py)."""
    from swing_systems import SYS, summary
    names = {}
    try:
        U = json.load(open(f"{OUT}/ath.json"))
        for k_ in ("near", "breakouts", "tracked", "week_close", "day_close"):
            for r_ in U.get(k_) or []:
                names.setdefault(r_["symbol"], r_.get("name"))
    except Exception:  # noqa: BLE001
        pass
    R = sorted(SWING, key=lambda r: r["signal"], reverse=True)
    for r in R:
        r["system"] = SYS[r["sys"]]; r["name"] = names.get(r["symbol"]) or ""
        r["value_cr"] = round(vals.get(r["symbol"], 0) / UNIT, 2) if vals.get(r["symbol"]) else None
    live = [r for r in R if r["status"] in ("wait", "buy next open")]
    exits = [r for r in R if r["status"] == "exit next open"]
    hold = [r for r in R if r["status"] in ("open", "exit next open")]
    fwd = "2026-12-07"                                # forward record starts the first session after these were built
    out = dict(asof=asof, generated=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), forward_from=fwd,
               systems={k: dict(name=v, paper_12m=summary([r for r in R if r["sys"] == k]),
                                forward=summary([r for r in R if r["sys"] == k and r["signal"] >= fwd])) for k, v in SYS.items()},
               signals=clean(live), exits=clean(exits), open=clean(hold), record=clean(R[:600]))
    json.dump(out, open(f"{OUT}/swing_systems.json", "w"), indent=0, allow_nan=False)
    print("swing systems:", {k: v["paper_12m"] for k, v in out["systems"].items()}, "signals", len(live), "exits", len(exits))


def daily_block(x, n=320):
    """Last n daily bars with EMA 9/21/50 for the app's setup chart (Today tab)."""
    c = x.Close
    e = {k: c.ewm(span=k, adjust=False).mean() for k in (9, 21, 50)}
    x = x.tail(n)
    rd = lambda a: [None if not np.isfinite(v) else round(float(v), 2) for v in np.asarray(a, dtype=float)[-n:]]  # noqa: E731
    return dict(t=[str(i.date()) for i in x.index], o=rd(x.Open), h=rd(x.High), l=rd(x.Low), c=rd(x.Close),
                e9=rd(e[9]), e21=rd(e[21]), e50=rd(e[50]))


def light_level():
    """Traffic light as the app shows it (docs/app.js mxLight): 9/21 breadth sells > buys over 10 sessions (trend_scan.json) and the
    market index below its 30-week average (world.json). RED = both, AMBER = one, GREEN = neither, None if unknown."""
    try:
        br = json.load(open(f"{OUT}/trend_scan.json")).get("breadth") or {}
        idx = {"NSE": "^NSEI", "US": "^GSPC", "ASX": "^AXJO", "UK": "^FTSE"}[MARKET]
        wi = (json.load(open("data/scan/world.json")).get("indices") or {}).get(idx) or {}
        b = br.get("buys10") is not None and br.get("sells10", 0) > br.get("buys10", 0); i = wi.get("up") is False
        return "RED" if b and i else "AMBER" if b or i else "GREEN"
    except Exception:  # noqa: BLE001
        return None


def main():
    os.makedirs(CH, exist_ok=True)
    from zoneinfo import ZoneInfo
    today = datetime.now(timezone.utc).astimezone(ZoneInfo({"NSE": "Asia/Kolkata", "US": "America/New_York", "ASX": "Australia/Sydney", "UK": "Europe/London"}[MARKET])).date()
    global SEC, BENCH
    try:
        from sector_state import load_bench, stock_rs
        SEC = json.load(open(f"{OUT}/sectors.json")); BENCH = load_bench(f"{OUT}/sector_hist.csv.gz")
    except Exception:  # noqa: BLE001
        SEC, BENCH = None, None
        stock_rs = lambda *a_: {}  # noqa: E731
    if MARKET == "NSE":
        u = nse_symbols(bse=True)                          # 17 Nov 2026: main board + SME + liquid BSE-only (Rs 100 / liquidity floors apply)
    else:
        from global_universe import symbols
        u = symbols(MARKET)
    name = dict(zip(u.symbol, u.name)) if "name" in u else {}
    BOARD.update(dict(zip(u.symbol, u.board)) if "board" in u else {})
    sym_of = dict(zip(u.ticker, u.symbol))
    tick = list(u.ticker)
    print("symbols", len(tick), flush=True)
    events, near, charts, vals = [], [], {}, {}
    R1Y = {}
    for a in range(0, len(tick), 80):
        chunk = tick[a:a + 80]
        dd = None
        for _ in range(3):
            try:
                dd = yf.download(chunk, period="max", interval="1d", auto_adjust=False, progress=False, group_by="column",
                                 threads=True)
                break
            except Exception as e:  # noqa: BLE001
                print("retry", a, e, flush=True); time.sleep(20)
        if dd is None or dd.empty:
            continue
        for t in chunk:
            sym = sym_of.get(t, t)
            try:
                x = pd.DataFrame({k: dd[k][t] for k in ("Open", "High", "Low", "Close", "Volume")}).dropna(subset=["Close"])
                if len(x):
                    from session import drop_partial as _dp
                    _xl = _dp(x, MARKET)
                    if len(_xl):
                        LAST_BAR[0] = max(LAST_BAR[0], _xl.index[-1].date()) if LAST_BAR[0] else _xl.index[-1].date()
                if len(x) and x.index.max() < pd.Timestamp(today) - pd.Timedelta(days=10):
                    continue
                if not len(x) or float(x.Close.iloc[-1]) < MCL_MIN:
                    continue
                low_px = float(x.Close.iloc[-1]) < MIN_CLOSE
                if not low_px:
                    vals[sym] = float((x.Close * x.Volume).tail(20).mean())
                if len(x) >= 252:                              # 1-year return for the 1-99 RS rating (17 Nov 2026)
                    R1Y[sym] = float(x.Close.iloc[-1] / x.Close.iloc[-252] - 1)
                ev, nr, ch = analyse(sym, x, today)
                sw_hit = False
                if MARKET == "NSE" and len(x) >= 300 and float(x.Close.iloc[-1]) >= MIN_CLOSE:
                    try:                                   # 5 Dec 2026: the three swing systems on the same (split-fixed) bars
                        from swing_systems import eval_stock
                        from adjust import fix_gaps
                        from session import drop_partial as _dp2
                        xs = _dp2(x.dropna(subset=["Close"]), MARKET); xs = xs[(xs.Close > 0) & (xs.High > 0)]
                        o_, h_, l_, c_, v_ = fix_gaps(xs.Open, xs.High, xs.Low, xs.Close, xs.Volume)
                        xs = pd.DataFrame({"Open": o_, "High": h_, "Low": l_, "Close": c_, "Volume": v_}, index=xs.index)
                        if float((xs.Close * xs.Volume).tail(60).mean()) >= 5e7:        # Rs 5 cr/day+: member of the sector / industry / theme indices
                            WKLY[sym] = pd.DataFrame({"h": xs.High.resample("W-FRI").max(), "l": xs.Low.resample("W-FRI").min(),
                                                      "c": xs.Close.resample("W-FRI").last()}).dropna()
                        for k_, L_ in eval_stock(xs).items():
                            for r_ in L_:
                                SWING.append(dict(r_, symbol=sym))
                                if r_.get("status") in ("wait", "buy next open", "open", "exit next open"):
                                    sw_hit = True
                    except Exception as e:  # noqa: BLE001
                        print("swing", sym, str(e)[:80])
                if low_px:          # below the tested price floor: month-close list only, no signals
                    ev, nr = [], None
                    if not (ch and ch.get("mclose")):
                        continue
                    for L_ in (MCLOSE, WCLOSE, DCLOSE):
                        if L_ and L_[-1]["symbol"] == sym:
                            L_[-1]["low_price"] = True
                    for L_ in (WSHORT, DSHORT):            # no penny stocks on the short watch (15 Nov 2026)
                        if L_ and L_[-1]["symbol"] == sym:
                            L_.pop()
                if ev or nr:
                    rsd = stock_rs(sym, x.Close, SEC, BENCH)
                    if BOARD.get(sym, "main") != "main":
                        rsd = dict(rsd, board=BOARD[sym])
                    for e_ in ev:
                        e_.update(rsd)
                    if nr:
                        nr.update(rsd)
            except Exception as e:  # noqa: BLE001
                print("fail", sym, e); continue
            events += ev
            if nr:
                near.append(nr)
            if ch and ch.get("mclose") and SEC:
                rsd_ = stock_rs(sym, x.Close, SEC, BENCH)
                for L_ in (MCLOSE, WCLOSE, DCLOSE, WSHORT, DSHORT):
                    if L_ and L_[-1]["symbol"] == sym:
                        L_[-1].update(rsd_)
            if ev or nr or (ch and ch.get("mclose")) or sw_hit:
                ch = ch or {}
                ch["d"] = daily_block(x)                        # daily bars for the app's Today chart (11 Nov 2026)
                charts[sym] = ch
        print(a + len(chunk), "done;", len(events), "signals,", len(near), "near", flush=True)
        time.sleep(1)
    rk = pd.Series(vals).rank(ascending=False, method="first")
    size = pd.cut(rk, {"NSE": [0, 100, 250, 500, 1e9], "US": [0, 500, 1500, 3000, 1e9], "ASX": [0, 100, 300, 600, 1e9], "UK": [0, 100, 200, 300, 1e9]}[MARKET], labels=["Large", "Mid", "Small", "Micro"]).astype(str).to_dict()
    E = pd.DataFrame(events)
    N = pd.DataFrame(near)
    # 17 Nov 2026: easy-to-read 1-99 ratings. rs_rating = percentile of the stock's 1-year return among every stock scanned
    # (99 = beat 99% of them, like IBD's RS rating); sector_pct / theme_pct = percentile of that index's 6-month RS among all
    # indices tracked. Display only - the tested filters stay "RS above / below zero".
    RSR = (pd.Series(R1Y).rank(pct=True) * 98 + 1).round().astype(int).to_dict() if R1Y else {}
    try:
        from sector_state import tag_for, stock_rs, topdown  # noqa: F401
        sec = json.load(open(f"{OUT}/sectors.json"))
    except Exception:  # noqa: BLE001
        sec = None
    for df in (E, N):
        if len(df):
            df["name"] = df.symbol.map(name).fillna("")
            df["size"] = df.symbol.map(size)
            if sec:
                t = [tag_for(s_, sec) for s_ in df.symbol]
                df["industry"], df["sector_index"], df["sector_tag"] = [x[0] for x in t], [x[1] for x in t], [x[2] for x in t]
                ix_ = sec.get("indices") or {}
                df["sector_rs"] = [(ix_.get(x[1]) or {}).get("rs_6m") if x[1] else None for x in t]
                df["sector_rs_up"] = [(ix_.get(x[1]) or {}).get("rs_6m_up") if x[1] else None for x in t]
                df = topdown(df, sec)
            df["rs_rating"] = df.symbol.map(RSR)
            if sec:
                allrs = pd.Series([v.get("rs_6m") for v in (sec.get("indices") or {}).values() if v.get("rs_6m") is not None], dtype=float)
                pctl = lambda v: int(round((allrs < v).mean() * 98 + 1)) if v is not None and np.isfinite(v) and len(allrs) else None  # noqa: E731
                for col, src in (("sector_pct", "sector_rs"), ("theme_pct", "theme_rs")):
                    if src in df:
                        df[col] = [pctl(v) for v in pd.to_numeric(df[src], errors="coerce")]
    cur = pd.Timestamp(today).to_period("M")
    if len(E):
        E["date"] = pd.to_datetime(E.date)
        E = E.sort_values("date").groupby("symbol").tail(1)          # latest signal per stock
        E["order"] = np.select([E.status == "exit next open", E.status == "open"], [0, 1], 2)
        E = E.sort_values(["order", "date"], ascending=[True, False]).drop(columns="order")
        brk = E[(E.status == "open") & (E.date.dt.to_period("M") >= cur - 1)]
    else:
        brk = E
    if len(N):
        N = N.sort_values("gap_pct")
    def tagsort(rows, base_col, weak_first=False):
        D_ = pd.DataFrame(rows)
        if not len(D_):
            return D_
        D_["name"] = D_.symbol.map(name).fillna(""); D_["size"] = D_.symbol.map(size)
        if sec:
            t_ = [tag_for(s_, sec) for s_ in D_.symbol]
            D_["industry"], D_["sector_index"], D_["sector_tag"] = [x[0] for x in t_], [x[1] for x in t_], [x[2] for x in t_]
            ix_ = sec.get("indices") or {}
            D_["sector_rs"] = [(ix_.get(x[1]) or {}).get("rs_6m") if x[1] else None for x in t_]
        D_["rs_rating"] = D_.symbol.map(RSR)
        # 15 Nov 2026: strongest sectors first (leading > uptrend > mixed > weak > untagged), then sector RS, long cups, base
        D_["_o"] = D_.get("sector_tag", pd.Series(index=D_.index, dtype=object)).map({"leading": 0, "uptrend": 1, "mixed": 2, "weak": 3}).fillna(4)
        D_["_r"] = pd.to_numeric(D_.get("sector_rs", pd.Series(index=D_.index, dtype=float)), errors="coerce").fillna(-999)
        if weak_first:   # short watch list: weakest sectors first
            D_["_o"] = D_["_o"].where(D_["_o"] < 4, -1)
            return D_.sort_values(["_o", "_r", "long_cup", base_col], ascending=[False, True, False, False]).drop(columns=["_o", "_r"])
        return D_.sort_values(["_o", "_r", "long_cup", base_col], ascending=[True, False, False, False]).drop(columns=["_o", "_r"])
    MC = tagsort(MCLOSE, "base_months"); WC = tagsort(WCLOSE, "base"); DC = tagsort(DCLOSE, "base")
    WS_ = tagsort(WSHORT, "base", True); DS_ = tagsort(DSHORT, "base", True)
    CW = tagsort(CUPW, "cup_days")
    if len(CW):
        try:                                               # industry lane (same as the trade plan's) - weak lanes are flagged, not dropped
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            from trade_plan import lanes as _lanes
            G_ = json.load(open(f"{OUT}/group_pulse.json")); LN_ = _lanes(G_); GS_ = G_.get("stock") or {}
            CW["group"] = [(GS_.get(s_) or [None])[0] for s_ in CW.symbol]
            CW["lane"] = [(LN_.get(g_) or [None])[0] if g_ else None for g_ in CW.group]
        except Exception as e:  # noqa: BLE001
            print("cup watch lanes", str(e)[:80])
        CW["_s"] = CW.status.map({"breakout": 0, "near": 1})
        CW = CW.sort_values(["_s", "cup_days"], ascending=[True, False]).drop(columns=["_s"])   # breakouts first, longest cups first
    keep = {r["symbol"] for r in SWING if r.get("status") in ("wait", "buy next open", "open", "exit next open")} | (set(E.symbol) if len(E) else set()) | (set(N.symbol) if len(N) else set()) | (set(MC.symbol) if len(MC) else set()) | (set(WC.symbol) if len(WC) else set()) | (set(DC.symbol) if len(DC) else set()) | (set(WS_.symbol) if len(WS_) else set()) | (set(DS_.symbol) if len(DS_) else set()) | (set(CW.symbol) if len(CW) else set())
    for f in os.listdir(CH):
        if f[:-5] not in keep:
            os.remove(os.path.join(CH, f))
    for s_, ch in charts.items():
        if s_ in keep:
            json.dump(clean(ch), open(f"{CH}/{s_}.json", "w"), separators=(",", ":"), allow_nan=False)
    data_asof = str(LAST_BAR[0]) if LAST_BAR[0] else str(today)   # last completed market close in the data
    out = dict(market=MARKET, asof=data_asof, scan_date=str(today), generated=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), scanned=len(vals),
               rules=dict(base_main=BASE_MAIN, base_min=BASE_MIN, near_pct=NEAR * 100, min_value_cr=MINVAL / UNIT, min_close=MIN_CLOSE),
               breakouts=clean(brk.to_dict("records")) if len(brk) else [],
               near=clean(N.to_dict("records")) if len(N) else [],
               tracked=clean(E.to_dict("records")) if len(E) else [],
               month_close=clean(MC.to_dict("records")) if len(MC) else [],
               week_close=clean(WC.to_dict("records")) if len(WC) else [], day_close=clean(DC.to_dict("records")) if len(DC) else [],
               week_short=clean(WS_.to_dict("records")) if len(WS_) else [], day_short=clean(DS_.to_dict("records")) if len(DS_) else [],
               cup_watch=clean(CW.to_dict("records")) if len(CW) else [],
               cup_watch_rules={k: dict(window=v[0], min_age=v[1], depth=v[2], near_pct=v[3] * 100, breakout_bars=v[4]) for k, v in CUPW_RULES.items()},
               wd_rules=dict(week_min=WK_MIN, week_depth=WK_DEP, week_window=WK_K, day_min=DY_MIN, day_depth=DY_DEP, day_window=DY_K))
    json.dump(out, open(f"{OUT}/ath.json", "w"), indent=0, allow_nan=False)
    if MARKET == "NSE":
        write_swing(data_asof, vals)
        try:                                           # 6 Dec 2026: market -> sector -> industry -> theme alignment (tools/align.py)
            from align import build as _align
            _align(WKLY, f"{OUT}/align.json", asof=data_asof)
        except Exception as e:  # noqa: BLE001
            print("align fail", str(e)[:120])
    print("breakouts", len(brk), "near", len(N), "tracked", len(E))
    nb = brk[brk.main] if len(brk) else brk
    ex = E[E.status == "exit next open"] if len(E) else E
    msg = [f"Monthly ATH scan {MARKET} {today}", f"New breakouts this/last month (base >= 2 y): {len(nb)}"]
    lvl = light_level()
    if lvl == "RED":    # 21 Nov 2026 (Amritpal: "Yes"): no new ATH buys on a RED traffic-light day; open trades keep their exit
        msg.insert(1, "RED light: skip new ATH buys today (open ATH trades keep their 30-week exit).")
    msg += [f"  {r.symbol} above {r.trigger:.2f} (ATH {r.ath_month}, base {r.base_months} m)" for r in nb.head(10).itertuples()]
    msg += [f"Sell next open (weekly close < 30-wk SMA): {', '.join(ex.symbol.head(15))}" if len(ex) else "No exits."]
    msg += [f"Near trigger (<= 5%): {', '.join(N[N.main].symbol.head(15))}" if len(N) else ""]
    telegram("\n".join(m for m in msg if m))


if __name__ == "__main__":
    main()
