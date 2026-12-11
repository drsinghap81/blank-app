"""11 Dec 2026 (Amritpal: hold a long MONTHLY Nifty future; when the market falls, add a short WEEKLY synthetic (sell ATM call + buy ATM
put), book it on the fall, and keep the long for the recovery -> "Yes" to a pilot).
The long is held throughout, so all the extra P&L comes from the short overlay; the test is whether a timing rule makes the overlay pay.
Data: Nifty index daily (Yahoo ^NSEI) + futures carry 6.5%/yr (the continuous futures file mis-states roll days). The weekly synthetic short is priced as a short Nifty future (synthetic = future within a few
points) with costs: 6 points to open+close (2 legs each way: bid-ask + charges + STT on the sold call) and 6 points for each weekly roll
(Tuesday expiry) while it is on. Signals on the close, acted on at that close. Rules:
  SMA20     : short while the close is below the 20-day average (on below, off when back above)
  DD2/B2    : short after a close 2% below the 20-day high close; book after a 2% bounce off the lowest close since the short
  DD3/B3    : the same with 3% / 3%
  DD2/SMA   : short after a 2% drop from the 20-day high; book when the close is back above the 20-day average
  TB        : short on the Top Bottom (Nifty live rules, both sides) SELL trades, off at their exit
Per lot (65): points and Rs a year from 2019 (Nifty weeklies) and 2015; worst fall of long+overlay vs long alone; % of booked shorts
'given back' (Nifty closed below the booking price within the next 10 sessions)."""
import os
import sys
import numpy as np
import pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
import topbottom_backtest as tbb  # noqa: E402
LOT, OC, ROLL = 65, 6.0, 6.0

import yfinance as yf
# the continuous futures file mis-states moves on roll days (the overnight gap mixes the move and the new contract's carry), so the
# daily moves come from the Nifty index, plus the futures carry (~6.5%/yr of the price per calendar day): the long earns it, the
# short synthetic pays it while on.
y = yf.download("^NSEI", start="2014-01-01", progress=False, auto_adjust=False)
y.columns = [cc[0] if isinstance(cc, tuple) else cc for cc in y.columns]; y.index = pd.to_datetime(y.index).tz_localize(None)
x = y[["Open", "High", "Low", "Close"]].dropna()
c, o = x.Close.to_numpy(float), x.Open.to_numpy(float)
gapd = np.r_[0, np.diff(x.index.values).astype("timedelta64[D]").astype(int)]
d = np.r_[0, np.diff(c)] + np.r_[0, c[:-1]] * 0.065 / 365 * gapd               # daily points of a held future (move + carry)
idx = x.index; n = len(c)
sma = pd.Series(c).rolling(20).mean().to_numpy(); hi20 = pd.Series(c).rolling(20).max().to_numpy()
tue = np.array([t.weekday() == 1 for t in idx])


def overlay(rule, a=0.02, b=0.02):
    on = np.zeros(n, bool); s = False; low = 1e18; books = []
    for i in range(20, n):
        if not s:
            go = (c[i] < sma[i]) if rule == "SMA20" else (c[i] <= hi20[i] * (1 - a))
            if go:
                s = True; low = c[i]
        else:
            low = min(low, c[i])
            off = (c[i] > sma[i]) if rule in ("SMA20", "DD/SMA") else (c[i] >= low * (1 + b))
            if off:
                s = False; books.append(i)
        on[i] = s
    return on, books


def tb_overlay():
    t = tbb.run_live(x[["Open", "High", "Low", "Close"]], tbb.Params(buffer_pct=0, buffer_pts=12, event_exit=False, day_sl_pct=1, max_sl_pct=2, be_pct=2, gap_pct=1))
    on = np.zeros(n, bool); books = []
    for _, r in t[t.Side == "SELL"].iterrows():
        i0 = idx.searchsorted(pd.Timestamp(r.EntryDate)); i1 = idx.searchsorted(pd.Timestamp(r.ExitDate)) if pd.notna(r.ExitDate) else n - 1
        on[i0:i1] = True; books.append(min(i1, n - 1))
    return on, books


def report(name, on, books):
    held = np.r_[False, on[:-1]]                          # short decided on close i earns day i+1
    starts = np.sum(on[1:] & ~on[:-1]) + int(on[0])
    ov = -d * held - ROLL * (held & tue)
    ov[np.r_[on[1:] & ~on[:-1], False]] -= 0          # opening cost booked below
    cost = starts * OC
    for lab, t0 in (("2019+", "2019-02-11"), ("2015+", "2015-01-01"), ("last 1y", str((idx[-1] - pd.DateOffset(years=1)).date())), ("last 3y", str((idx[-1] - pd.DateOffset(years=3)).date()))):
        m = idx >= pd.Timestamp(t0); yrs = (idx[-1] - pd.Timestamp(t0)).days / 365.25
        st = np.sum((on[1:] & ~on[:-1])[m[1:]]); o_pts = ov[m].sum() - st * OC
        L = np.cumsum(d[m]); C = np.cumsum(d[m] + ov[m])
        ddL = (L - np.maximum.accumulate(np.maximum(L, 0))).min(); ddC = (C - np.maximum.accumulate(np.maximum(C, 0))).min()
        bk = [i for i in books if m[i]]; gb = np.mean([c[i + 1:i + 11].min() < c[i] for i in bk if i + 11 < n]) * 100 if bk else 0
        print(f"R| {name:8s} {lab:7s} | overlay {o_pts / yrs:+6.0f} pts/yr = Rs {o_pts / yrs * LOT:+8,.0f}/yr per lot | short on {held[m].mean() * 100:4.1f}% of days, "
              f"{st / yrs:4.1f} shorts/yr | long alone {L[-1] / yrs:+5.0f} pts/yr worst fall {ddL:+6.0f} | long+overlay {C[-1] / yrs:+5.0f} pts/yr worst fall {ddC:+6.0f} | "
              f"booked then fell further within 10 days {gb:.0f}%", flush=True)
    by = pd.Series(ov, index=idx).groupby(idx.year).sum()
    print(f"R| {name:8s} by year (overlay pts): " + ", ".join(f"{y} {v:+.0f}" for y, v in sorted(by.items(), reverse=True) if y >= 2015), flush=True)


for nm, (rule, a, b) in {"SMA20": ("SMA20", 0, 0), "DD2/B2": ("DD", 0.02, 0.02), "DD3/B3": ("DD", 0.03, 0.03), "DD2/SMA": ("DD/SMA", 0.02, 0)}.items():
    on, bk = overlay(rule, a, b); report(nm, on, bk)
on, bk = tb_overlay(); report("TB", on, bk)
