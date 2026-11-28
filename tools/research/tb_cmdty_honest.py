"""Honest re-check of Top Bottom on MCX commodities (29 Nov 2026, Amritpal: "Does it work on all other like gold silver" -> "Yes").
The 24 Nov test (claude/top-bottom-mcx-minis-test.md) booked the entry-day stop at its level after checking it on the close - the flaw
that made coins look far better than they were. Here:
 A. DAILY 2010 -> now (Yahoo COMEX / NYMEX front month; % returns, so no USD/INR needed): the live sleeve versions under the three
    entry-day stop bookings - "stop" (old, generous), "close" (exit at the close), "intraday" (any touch of the day's range: worst case).
 B. HOURLY, last ~2 years (Yahoo 60-minute bars, grouped into MCX days 09:00-23:30 IST): the server's minute engine
    (tools/live_server/tb_min_bt.minute_engine) stepping bar by bar - the real order of events inside the day - next to the three daily
    bookings on the same window, to see which daily figure is closest to reality.
Versions = the live MCX bots: crude both sides; silver and natural gas buy only above the 200-day; gold buy only. Buffer 0.05%,
1/2/2, gap 1%. Cost 0.06% a round trip. Returns on full contract value, compounded per trade. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, "..")); sys.path.insert(0, os.path.join(HERE, "..", "live_server"))
import topbottom_backtest as tbb  # noqa: E402
import tb_min_bt as mb  # noqa: E402

COST = 0.0006
SLEEVES = [("CRUDE", "CL=F", "both", False), ("SILVER", "SI=F", "buy >200d", True), ("NATGAS", "NG=F", "buy >200d", True), ("GOLD", "GC=F", "buy", False),
           ("SILVER", "SI=F", "buy (no filter)", False), ("NATGAS", "NG=F", "buy (no filter)", False)]


def daily(t):
    d = yf.download(t, start="2009-01-01", progress=False, auto_adjust=False)
    d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]; d.index = pd.to_datetime(d.index).tz_localize(None)
    d = d[["Open", "High", "Low", "Close"]].dropna(); return d[(d.High >= d.Low) & (d.Low > 0)]


def comp(r):
    return (np.prod(1 + np.asarray(r)) - 1) * 100 if len(r) else 0.0


def stats(rets, dates, end, a=None):
    r = pd.Series(rets, index=pd.to_datetime(dates)).sort_index()
    if a is not None:
        r = r[r.index >= a]
    if not len(r):
        return dict(n=0)
    eq = (1 + r).cumprod(); dd = (eq / eq.cummax() - 1).min() * 100
    yrs = max(0.5, (r.index[-1] - r.index[0]).days / 365.25)
    w = {f"{y}y": round(comp(r[r.index > end - pd.DateOffset(years=y)]), 1) for y in (1, 2, 3, 5)}
    return dict(n=len(r), win=round((r > 0).mean() * 100), cagr=round((eq.iloc[-1] ** (1 / yrs) - 1) * 100, 1), dd=round(dd, 1), total=round((eq.iloc[-1] - 1) * 100, 1), **w)


def run_daily(df, both, filt, fill, start_flat=None):
    p = tbb.Params(buffer_pct=0.05, buffer_pts=0, event_exit=False, long_only=not both, day_sl_pct=1, max_sl_pct=2, be_pct=2, gap_pct=1,
                   day_sl_fill=fill, start_flat_on=start_flat)
    t = tbb.run_live(df, p); t = t[~t.Open]
    if filt and len(t):
        above = (df.Close > df.Close.rolling(200).mean()).shift(1)
        t = t[[bool(above.get(pd.Timestamp(e), False)) for e in t.EntryDate]]
    return list(t.Pct / 100 - COST), list(pd.to_datetime(t.ExitDate))


def hourly_days(t):
    h = yf.download(t, period="730d", interval="60m", progress=False, auto_adjust=False)
    h.columns = [c[0] if isinstance(c, tuple) else c for c in h.columns]
    idx = pd.to_datetime(h.index); idx = (idx.tz_convert("Asia/Kolkata") if idx.tz is not None else idx.tz_localize("UTC").tz_convert("Asia/Kolkata")).tz_localize(None)
    h.index = idx; h = h[["Open", "High", "Low", "Close"]].dropna(); h = h[(h.High >= h.Low) & (h.Low > 0)]
    hm = h.index.strftime("%H:%M"); h = h[(hm >= "09:00") & (hm <= "23:30")]
    days = {}
    for k, r in h.iterrows():
        days.setdefault(k.strftime("%Y-%m-%d"), []).append((k.strftime("%Y-%m-%dT%H:%M"), float(r.Open), float(r.High), float(r.Low), float(r.Close)))
    return {d: v for d, v in days.items() if len(v) >= 8}


def main():
    cache = {}
    for name, tk, lab, filt in SLEEVES:
        if tk not in cache:
            cache[tk] = daily(tk)
        df = cache[tk]; df = df[df.index >= "2010-01-01"]; end = df.index[-1]; both = lab == "both"
        print(f"R| ===== {name} ({tk}) {lab} | daily {df.index[0].date()} -> {end.date()}", flush=True)
        for fill in ("stop", "close", "intraday"):
            r, d = run_daily(df, both, filt, fill)
            print(f"R| A daily 2010+ [{fill:8}] {stats(r, d, end)}", flush=True)
        # B: hourly window
        try:
            days = hourly_days(tk)
        except Exception as ex:  # noqa: BLE001
            print(f"R| B hourly failed {ex}", flush=True); continue
        D = sorted(days); a = pd.Timestamp(D[0]) + pd.Timedelta(days=40)
        sma = df.Close.rolling(200).mean(); above = (df.Close > sma).shift(1)
        long_ok = {d: bool(above.asof(pd.Timestamp(d))) for d in D} if filt else None
        tr, _ = mb.minute_engine(days, 0.0, not both, bpct=0.05, long_ok=long_ok)
        tr = [t for t in tr if pd.Timestamp(t[0]) >= a]
        r = [t[1] * (t[4] / t[2] - 1) - COST for t in tr]; dts = [t[3] for t in tr]
        hend = pd.Timestamp(D[-1])
        print(f"R| B hourly {D[0]} -> {D[-1]} ({len(D)} MCX days), trades from {a.date()}: HOURLY REPLAY {stats(r, dts, hend)}", flush=True)
        dd = pd.DataFrame({k: [] for k in ("Open", "High", "Low", "Close")})
        hb = pd.DataFrame([(days[x][0][1], max(b[2] for b in days[x]), min(b[3] for b in days[x]), days[x][-1][4]) for x in D],
                          columns=["Open", "High", "Low", "Close"], index=pd.to_datetime(D))
        for fill in ("stop", "close", "intraday"):
            p = tbb.Params(buffer_pct=0.05, buffer_pts=0, event_exit=False, long_only=not both, day_sl_pct=1, max_sl_pct=2, be_pct=2, gap_pct=1, day_sl_fill=fill)
            t = tbb.run_live(hb, p); t = t[(~t.Open) & (pd.to_datetime(t.EntryDate) >= a)]
            if filt and len(t):
                t = t[[bool(long_ok.get(str(pd.Timestamp(e).date()), False)) for e in t.EntryDate]]
            print(f"R| B same window, daily bars [{fill:8}] {stats(list(t.Pct / 100 - COST), list(pd.to_datetime(t.ExitDate)), hend)}", flush=True)
        yr = pd.Series(r, index=pd.to_datetime(dts)).groupby(lambda x: x.year).apply(lambda x: round(comp(x), 1)).to_dict() if r else {}
        print(f"R| B hourly by year {yr}", flush=True)


if __name__ == "__main__":
    main()
