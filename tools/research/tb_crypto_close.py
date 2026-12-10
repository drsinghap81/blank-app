"""10 Dec 2026 (Amritpal, after 5 straight Top Bottom BTC paper losses, 3 of them entry-day stops on wicks: "Is the high low wick a
problem" -> "Yes" to testing close-based rules).
Top Bottom, INDEX rules 1/2/2 (the crypto paper bot), both sides, buffer 0.05%, daily UTC candles built from Binance USDT-M 5m bars
(2020+; the 5m bars give the exact order of the entry and the entry-day stop: version A0),
CoinDCX cost 0.15% a round trip, 1x compounded. Versions:
  A  wick entry (buy/sell-stop) + entry-day stop live all day on wicks (= the paper bot)          [run_live day_sl_fill=intraday]
  B  wick entry + entry-day stop checked on the CLOSE, booked at the stop                           [run_live day_sl_fill=stop]
  C  wick entry + entry-day stop on the close, exit AT the close                                    [run_live day_sl_fill=close]
  D  wick entry, ALL stops (entry-day, 2% max, breakeven, system point) only on a daily CLOSE beyond them, exit at that close
  E  CLOSE entry (enter at the close of a day that closes beyond the top/bottom + buffer), all stops on the close (D's exits)
  F  close entry, wick stops (max 2% / breakeven / system point as resting stop orders)
D-F are this file's own engine; it is checked against run_live (A, C) first: 'engine check' lines should match closely.
Newest windows first; 2018-23 vs 2024-26 split."""
import os, sys
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
import topbottom_backtest as tbb  # noqa: E402
COST = 0.0015; DAY, MAX, BE, GAP, BUF = 1.0, 2.0, 2.0, 1.0, 0.05


def yh(t):
    d = yf.download(t, start="2014-01-01", progress=False, auto_adjust=False)
    d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]; d.index = pd.to_datetime(d.index).tz_localize(None)
    x = d[["Open", "High", "Low", "Close"]].dropna(); return x[(x.High >= x.Low) & (x.Low > 0)]


def engine(df, entry="wick", stop="wick", day="intraday", swing=0.0):
    o, h, l, c = (df[k].to_numpy(float) for k in ("Open", "High", "Low", "Close")); idx = df.index
    T, B, _ = tbb.confirmed_swings(c, swing); n = len(c)
    usedT = usedB = np.nan; pos = 0; ent = 0.0; ei = 0; be = False; out = []
    buf = lambda x: x * BUF / 100  # noqa: E731

    def close(i, px, why):
        nonlocal pos
        out[-1].update(x=idx[i], r=(px / out[-1]["e"] - 1) * out[-1]["s"] - COST, why=why); pos = 0

    def open_(i, s, px):
        nonlocal pos, ent, ei, be
        pos, ent, ei, be = s, px, i, False; out.append(dict(t=idx[i], s=s, e=px))

    def daystop(i, s, px):
        st = px * (1 - s * DAY / 100)
        if day == "exact":     # 5-minute bars: the stop counts only if touched AFTER the entry fill that day
            m = M5.get(idx[i].normalize())
            if m is None:
                return
            mh, ml = m
            k = np.argmax(mh >= px) if s > 0 else np.argmax(ml <= px)
            if s > 0 and not (mh >= px).any() or s < 0 and not (ml <= px).any():
                k = 0
            after = ml[k + 1:] if s > 0 else mh[k + 1:]
            if len(after) and ((s > 0 and after.min() <= st) or (s < 0 and after.max() >= st)):
                close(i, st, "day SL")
            return
        if day == "intraday":
            if (s > 0 and l[i] <= st) or (s < 0 and h[i] >= st):
                close(i, st, "day SL")
        elif (s > 0 and c[i] <= st) or (s < 0 and c[i] >= st):
            close(i, c[i] if day == "close" else st, "day SL")

    for i in range(1, n):
        top, bot = T[i - 1], B[i - 1]
        bl = top + buf(top) if not np.isnan(top) and top != usedT else np.nan
        sl = bot - buf(bot) if not np.isnan(bot) and bot != usedB else np.nan
        if pos and i > ei:
            prot = ent * (1 - pos * MAX / 100)
            if pos > 0 and not np.isnan(bot):
                prot = max(prot, bot - buf(bot))
            if pos < 0 and not np.isnan(top):
                prot = min(prot, top + buf(top))
            if be:
                prot = max(prot, ent) if pos > 0 else min(prot, ent)
            if stop == "wick":
                hit = (pos > 0 and l[i] <= prot) or (pos < 0 and h[i] >= prot); px = (min(o[i], prot) if pos > 0 else max(o[i], prot)) if hit else 0
            else:
                hit = (pos > 0 and c[i] <= prot) or (pos < 0 and c[i] >= prot); px = c[i]
            if hit:
                s = pos; issys = (s > 0 and not np.isnan(sl) and abs(prot - sl) < 1e-9) or (s < 0 and not np.isnan(bl) and abs(prot - bl) < 1e-9)
                close(i, px, "system" if issys else ("BE" if be else "max SL"))
                if issys:
                    if s > 0:
                        usedB = bot
                    else:
                        usedT = top
                    lvl = sl if s > 0 else bl
                    gapped = entry == "wick" and ((s > 0 and o[i] < lvl) or (s < 0 and o[i] > lvl)) and abs(o[i] - lvl) / lvl * 100 > GAP
                    if not gapped:
                        open_(i, -s, px)
                        if entry == "wick" and stop == "wick":
                            daystop(i, -s, px)
                continue
            fav = ((h[i] if stop == "wick" else c[i]) - ent) / ent * 100 if pos > 0 else (ent - (l[i] if stop == "wick" else c[i])) / ent * 100
            if fav >= BE:
                be = True
            continue
        if pos:
            continue
        if entry == "wick":
            gl, gs = not np.isnan(bl) and h[i] >= bl, not np.isnan(sl) and l[i] <= sl
            if gl and gs:
                gl = abs(o[i] - bl) <= abs(o[i] - sl); gs = not gl
            if gl:
                usedT = top
                if o[i] > bl and (o[i] - bl) / bl * 100 > GAP:
                    continue
                px = max(o[i], bl); open_(i, 1, px)
                daystop(i, 1, px) if stop == "wick" else (close(i, c[i], "day SL") if c[i] <= px * (1 - DAY / 100) else None)
            elif gs:
                usedB = bot
                if o[i] < sl and (sl - o[i]) / sl * 100 > GAP:
                    continue
                px = min(o[i], sl); open_(i, -1, px)
                daystop(i, -1, px) if stop == "wick" else (close(i, c[i], "day SL") if c[i] >= px * (1 + DAY / 100) else None)
        else:
            if not np.isnan(bl) and c[i] > bl:
                usedT = top; open_(i, 1, c[i])
            elif not np.isnan(sl) and c[i] < sl:
                usedB = bot; open_(i, -1, c[i])
    T_ = pd.DataFrame([x for x in out if "r" in x]); return T_


def stats(T, a=None, b=None):
    x = T if a is None else T[(T.x >= a) & (T.x < b)]
    if not len(x):
        return "-"
    yrs = max(0.3, ((x.x.max() if a is None else b) - (x.t.min() if a is None else a)).days / 365.25)
    eq = np.cumprod(1 + x.r.values); dd = (eq / np.maximum.accumulate(np.maximum(eq, 1)) - 1).min()
    pf = x.r[x.r > 0].sum() / max(1e-9, -x.r[x.r < 0].sum())
    return f"{len(x) / yrs:.0f}/yr win {(x.r > 0).mean() * 100:.0f}% PF {pf:.2f} {eq[-1] ** (1 / yrs) * 100 - 100:+.0f}%/yr dd {dd * 100:.0f}%"


import runpy
SQ = runpy.run_path(os.path.join(HERE, "crypto_sma_squeeze.py"), run_name="lib")
for coin, bsym in (("BTC-USD", "BTCUSDT"), ("ETH-USD", "ETHUSDT")):
    d5 = SQ["load"](bsym, (2020, 1))
    M5 = {k: (g.h.values, g.l.values) for k, g in d5.groupby(d5.index.normalize())}
    df = d5.resample("1D").agg(dict(o="first", h="max", l="min", c="last")).dropna().rename(columns=dict(o="Open", h="High", l="Low", c="Close"))
    df = df[df.index < df.index[-1]]   # drop a partial last day
    end = df.index[-1]
    print(f"R| == {coin} {df.index[0].date()} -> {end.date()}", flush=True)
    for fill in ("intraday", "close"):
        t = tbb.run_live(df, tbb.Params(buffer_pct=BUF, buffer_pts=0, event_exit=False, day_sl_pct=DAY, max_sl_pct=MAX, be_pct=BE, gap_pct=GAP, day_sl_fill=fill))
        t = t[~t.Open] if "Open" in t else t; m = engine(df, "wick", "wick", fill)
        print(f"R| {coin} engine check {fill}: run_live {len(t)} trades, sum {(t.Pct / 100 - COST).sum() * 100:+.0f}% | this engine {len(m)} trades, sum {m.r.sum() * 100:+.0f}%", flush=True)
    V = {"A0 wick entry, day stop live all day, EXACT order from 5m bars (= the paper bot)": ("wick", "wick", "exact"),
         "A wick entry, day stop on wicks, pessimistic (low assumed after entry)": ("wick", "wick", "intraday"),
         "B wick entry, day stop on close at stop": ("wick", "wick", "stop"),
         "C wick entry, day stop on close at close": ("wick", "wick", "close"),
         "D wick entry, ALL stops on the close": ("wick", "close", "close"),
         "E close entry, all stops on the close": ("close", "close", "close"),
         "F close entry, wick stops": ("close", "wick", "close")}
    if os.environ.get("SWING_ONLY"):
        V = {}
        for sw in (0.0, 0.5, 1.0, 2.0, 3.0):
            for dy in ("exact", "close"):
                T = engine(df, "wick", "wick", dy, sw)
                rows = [("all", stats(T))] + [(f"last {y}y", stats(T, end - pd.DateOffset(years=y), end + pd.Timedelta(days=1))) for y in (1, 2, 3)] + \
                       [("2020-23", stats(T, pd.Timestamp("2020-01-01"), pd.Timestamp("2024-01-01"))), ("2024-26", stats(T, pd.Timestamp("2024-01-01"), end + pd.Timedelta(days=1)))]
                print(f"R| {coin} min swing {sw}% day stop {dy} | " + " | ".join(f"{k}: {v}" for k, v in rows), flush=True)
    for lab, (en, st, dy) in V.items():
        T = engine(df, en, st, dy)
        rows = [("all", stats(T))] + [(f"last {y}y", stats(T, end - pd.DateOffset(years=y), end + pd.Timedelta(days=1))) for y in (1, 2, 3)] + \
               [("2018-23", stats(T, pd.Timestamp("2018-01-01"), pd.Timestamp("2024-01-01"))), ("2024-26", stats(T, pd.Timestamp("2024-01-01"), end + pd.Timedelta(days=1)))]
        print(f"R| {coin} {lab} | " + " | ".join(f"{k}: {v}" for k, v in rows), flush=True)
        if lab[:1] in "ADE":
            ds = T[T.why == "day SL"]
            print(f"R| {coin} {lab[:1]} exits: " + ", ".join(f"{k} {v}" for k, v in T.why.value_counts().items()) + f" | day-SL trades avg {ds.r.mean() * 100 if len(ds) else 0:+.2f}%", flush=True)
