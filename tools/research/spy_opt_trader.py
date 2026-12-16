"""16 Dec 2026 (Amritpal: "can you backtest option trader on S&P option" -> "do both"). QUICK version: the option trader's live
rules read on SPY's own 5-minute candles (Yahoo keeps 60 days of 5-minute data), option P&L priced with Black-Scholes from the
VIX at each candle. The real test on moomoo's SPY option candles is being collected on the server (us_optlog.py).
Signal (live rules mapped to SPY):
  CALL: RSI(14) crosses above 60, close above the upper Bollinger band (20, 2), above the session VWAP, and SPY AND QQQ both above
        their previous close (the Nifty + Bank Nifty filter). PUT: the mirror (RSI below 40, lower band, under VWAP, both down).
  Entries 09:45-15:00 ET; variant LULL skips signals 12:00-14:00 ET (the live 11:00-14:30 IST lunch lull).
  Entry: a stop beyond the signal candle (its high for calls) within 3 candles, cancelled if the other end breaks first.
  Stop: the signal candle's other end. Exit (live): half at 1R, rest's stop to entry, rest out on a 5-EMA close; flat 15:55.
Option: ATM (strike = entry rounded to $1), 0DTE (SPY lists daily expiries) or the 5-trading-day weekly; IV = VIX / 100 at each candle
(0DTE: x1.15, short-dated options trade above the VIX). Costs: $0.02 a side a contract slippage + $1.50 a side a contract fees.
Reported: $ a contract a trade, % of premium, win rate, $ a day, and the SPY move in R for reference."""
import math, os
import numpy as np, pandas as pd
import yfinance as yf

P = os.environ.get("PILOT") == "1"


def get(sym):
    d = yf.download(sym, period="60d", interval="5m", auto_adjust=False, progress=False, prepost=False)
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    d = d.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].dropna()
    d.index = d.index.tz_convert("America/New_York")
    return d


def N(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs(S, K, T, v, cp):
    if T <= 1e-6:
        return max(0.0, S - K) if cp == "C" else max(0.0, K - S)
    s = v * math.sqrt(T); d1 = (math.log(S / K) + 0.5 * s * s) / s; d2 = d1 - s
    return S * N(d1) - K * N(d2) if cp == "C" else K * N(-d2) - S * N(-d1)


def T_left(ts, tenor):
    mins = max(0.0, (16 * 60) - (ts.hour * 60 + ts.minute))
    if tenor == "0DTE":
        return mins / (252 * 390)
    return (mins + 4 * 390) / (252 * 390)          # a weekly bought with ~5 trading days left


def run():
    spy, qqq = get("SPY"), get("QQQ")
    try:
        vix = get("^VIX").close
    except Exception:  # noqa: BLE001
        vix = None
    d = spy.copy(); day = d.index.date
    prev = pd.Series(d.close.groupby(day).last().shift().values, index=sorted(set(day)))
    d["prev"] = [prev.get(x) for x in day]
    q = qqq.reindex(d.index).ffill(); qprev = pd.Series(qqq.close.groupby(qqq.index.date).last().shift().values, index=sorted(set(qqq.index.date)))
    d["q"] = q.close; d["qprev"] = [qprev.get(x) for x in day]
    dl = d.close.diff(); up = dl.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean(); dn = (-dl.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    d["rsi"] = 100 - 100 / (1 + up / dn)
    m20 = d.close.rolling(20).mean(); sd = d.close.rolling(20).std(); d["bu"], d["bl"] = m20 + 2 * sd, m20 - 2 * sd
    tp = (d.high + d.low + d.close) / 3; d["vw"] = (tp * d.volume).groupby(day).cumsum() / d.volume.groupby(day).cumsum()
    d["e5"] = d.close.ewm(span=5, adjust=False).mean()
    d["vix"] = (vix.reindex(d.index).ffill() / 100) if vix is not None else 0.16
    d["vix"] = d["vix"].fillna(0.16)
    hm = d.index.hour * 60 + d.index.minute
    longs = (d.rsi > 60) & (d.rsi.shift() <= 60) & (d.close > d.bu) & (d.close > d.vw) & (d.close > d.prev) & (d.q > d.qprev)
    shorts = (d.rsi < 40) & (d.rsi.shift() >= 40) & (d.close < d.bl) & (d.close < d.vw) & (d.close < d.prev) & (d.q < d.qprev)
    window = (hm >= 9 * 60 + 45) & (hm <= 15 * 60)
    o, h, l, c, e5 = d.open.values, d.high.values, d.low.values, d.close.values, d.e5.values; idx = d.index; n = len(d)
    for lull in (False, True):
        for tenor in ("0DTE", "weekly"):
            rows = []; busy_until = -1
            for i in np.nonzero((longs | shorts).values & window)[0]:
                if i <= busy_until or (lull and 12 * 60 <= hm[i] < 14 * 60):
                    continue
                s = 1 if longs.iloc[i] else -1; trig = h[i] if s > 0 else l[i]; stop = l[i] if s > 0 else h[i]; risk = abs(trig - stop)
                if risk <= 0:
                    continue
                ent = None
                for j in range(i + 1, min(n, i + 4)):
                    if idx[j].date() != idx[i].date():
                        break
                    if (s > 0 and l[j] <= stop) or (s < 0 and h[j] >= stop):
                        break
                    if (s > 0 and h[j] >= trig) or (s < 0 and l[j] <= trig):
                        ent = j; break
                if ent is None:
                    continue
                epx = max(trig, o[ent]) if s > 0 else min(trig, o[ent]); K = round(epx); cp = "C" if s > 0 else "P"
                v0 = d.vix.iloc[ent] * (1.15 if tenor == "0DTE" else 1.0)
                prem0 = bs(epx, K, T_left(idx[ent], tenor), v0, cp)
                if prem0 < 0.05:
                    continue
                half, legs, st = False, [], stop; tgt = epx + s * risk; j = ent
                while True:
                    ts = idx[j]; v = d.vix.iloc[j] * (1.15 if tenor == "0DTE" else 1.0); T = T_left(ts, tenor)
                    hit_stop = (l[j] <= st) if s > 0 else (h[j] >= st)
                    if hit_stop:
                        px = min(st, o[j]) if s > 0 else max(st, o[j]); legs.append((0.5 if half else 1.0, bs(px, K, T, v, cp), (px - epx) * s / risk)); break
                    if not half and ((h[j] >= tgt) if s > 0 else (l[j] <= tgt)):
                        legs.append((0.5, bs(tgt, K, T, v, cp), 1.0)); half = True; st = epx
                    flat = ts.hour * 60 + ts.minute >= 15 * 60 + 55 or j + 1 >= n or idx[j + 1].date() != ts.date()
                    out5 = half and ((c[j] < e5[j]) if s > 0 else (c[j] > e5[j]))       # the 5-EMA exit is for the rest after 1R
                    if flat or out5:
                        legs.append((0.5 if half else 1.0, bs(c[j], K, T, v, cp), (c[j] - epx) * s / risk)); break
                    j += 1
                prem_out = sum(w * p for w, p, _ in legs); R = sum(w * r for w, _, r in legs)
                cost = 2 * 0.02 + 2 * 1.50 / 100
                rows.append(dict(t=idx[i], s=s, prem0=prem0, pnl_pct=(prem_out - prem0 - cost) / prem0, usd=(prem_out - prem0 - cost) * 100, R=R))
                busy_until = j
            T_ = pd.DataFrame(rows)
            lab = f"{tenor:6s} {'no lunch (12-14 ET)' if lull else 'all day'}"
            if T_.empty:
                print(f"R| {lab}: no trades", flush=True); continue
            days = len(set(d.index.date)); byd = T_.groupby(T_.t.dt.date).usd.sum()
            print(f"R| {lab} | {len(T_)} trades ({len(T_) / days:.1f}/day) | won {(T_.usd > 0).mean() * 100:.0f}% | avg ${T_.usd.mean():+.1f} a contract "
                  f"({T_.pnl_pct.mean() * 100:+.1f}% of premium, median premium ${T_.prem0.median():.2f}) | total ${T_.usd.sum():+.0f} | "
                  f"up days {(byd > 0).sum()}/{len(byd)} | worst day ${byd.min():+.0f} | SPY move {T_.R.mean():+.2f}R | calls {(T_.s > 0).sum()} ${T_[T_.s > 0].usd.sum():+.0f}, "
                  f"puts {(T_.s < 0).sum()} ${T_[T_.s < 0].usd.sum():+.0f}", flush=True)
    print(f"R| data {d.index[0]:%Y-%m-%d} -> {d.index[-1]:%Y-%m-%d}, {len(set(d.index.date))} sessions; VIX {'from Yahoo' if vix is not None else 'missing (16% used)'}", flush=True)


run()
