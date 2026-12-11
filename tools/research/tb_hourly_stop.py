"""11 Dec 2026 (Amritpal: "Run it"): live Top Bottom sleeves, EXACT intraday order from hourly bars (Yahoo, last ~2 years).
Pilot (top-bottom-live-sleeves-min-turn-pilot) showed the 1% entry-day stop decides everything: live all day (daily-bar worst case)
-> flat / negative; checked on the close -> positive. Hourly bars settle the order of entry fill vs stop for the period the bots trade in.
Stop styles: EXACT = entry-day stop live all day, touched only AFTER the entry (hourly path, = the live bots);
CLOSE = checked on the daily close, exit at the close; NONE = no entry-day stop (max stop / breakeven / system point only).
Min turn 0 / 0.5 / 1%. Sleeves (live rules): Bank Nifty both 1/2/2 (^NSEBANK index), L&T and BEL buy only 1.5/3/3 (.NS shares),
MCX crude both, gold / silver / nat gas buy only 1/2/2 (COMEX/NYMEX in USD - % returns; the 200-day filter on silver / nat gas is
not applied). Costs a round trip: index 0.05%, MCX 0.06%, stocks 0.1%. 1x, compounded per trade. Daily candles built from the hourly bars
in the exchange's own time zone."""
import os
import sys
import numpy as np
import pandas as pd
import yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
import topbottom_backtest as tbb  # noqa: E402
COST = 0.0015; DAY, MAX, BE, GAP, BUF = 1.0, 2.0, 2.0, 1.0, 0.05
SL = [("BANKNIFTY", "^NSEBANK", "Asia/Kolkata", False, (1, 2, 2), 0.0005), ("CRUDE", "CL=F", "America/New_York", False, (1, 2, 2), 0.0006),
      ("GOLD", "GC=F", "America/New_York", True, (1, 2, 2), 0.0006), ("SILVER", "SI=F", "America/New_York", True, (1, 2, 2), 0.0006),
      ("NATGAS", "NG=F", "America/New_York", True, (1, 2, 2), 0.0006), ("LT", "LT.NS", "Asia/Kolkata", True, (1.5, 3, 3), 0.001),
      ("BEL", "BEL.NS", "Asia/Kolkata", True, (1.5, 3, 3), 0.001)]


def hourly(t, tz):
    d = yf.download(t, period="730d", interval="1h", progress=False, auto_adjust=False)
    d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]
    d = d[["Open", "High", "Low", "Close"]].dropna(); d.index = pd.to_datetime(d.index)
    d.index = (d.index.tz_localize("UTC") if d.index.tz is None else d.index).tz_convert(tz)
    return d[(d.High >= d.Low) & (d.Low > 0)]


def engine(df, entry="wick", stop="wick", day="intraday", swing=0.0, long_only=False, M5=None):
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
        if day == "none":
            return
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
                    if not gapped and not (long_only and s > 0):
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
            elif gs and long_only:
                usedB = bot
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




def run():
    global COST, DAY, MAX, BE
    rows = []
    for nm, tk, tz, lo, (dy, mx, be), cost in (SL[:3] if os.environ.get("PILOT") else SL):
        try:
            h = hourly(tk, tz)
        except Exception as ex:  # noqa: BLE001
            print(f"R| {nm}: no hourly data ({str(ex)[:80]})", flush=True); continue
        g = h.groupby(h.index.date)
        df = pd.DataFrame(dict(Open=g.Open.first(), High=g.High.max(), Low=g.Low.min(), Close=g.Close.last())); df.index = pd.to_datetime(df.index)
        M5 = {pd.Timestamp(k): (v.High.values, v.Low.values) for k, v in g}
        COST, DAY, MAX, BE = cost, dy, mx, be
        end = df.index[-1]; print(f"R| == {nm} ({'buy only' if lo else 'both sides'}, {dy}/{mx}/{be}) {df.index[0].date()} -> {end.date()} ({len(h)} hourly bars)", flush=True)
        for sw in (0.0, 0.5, 1.0):
            for lab, dmode in (("EXACT stop all day", "exact"), ("CLOSE-checked stop", "close"), ("NO entry-day stop", "none")):
                T = engine(df, "wick", "wick", dmode, sw, lo, M5)
                a = stats(T); y1 = stats(T, end - pd.DateOffset(years=1), end + pd.Timedelta(days=1))
                print(f"R| {nm:9s} min turn {sw:.1f}% | {lab:18s} | all: {a} | last 1y: {y1}", flush=True)
                if len(T):
                    eq = np.prod(1 + T.r.values); rows.append((nm, sw, lab, float(eq)))
    print("R| ===== average total return per sleeve over the window, by stop style and min turn", flush=True)
    R = pd.DataFrame(rows, columns=["nm", "sw", "lab", "tot"])
    for (sw, lab), x in R.groupby(["sw", "lab"]):
        print(f"R| min turn {sw:.1f}% | {lab:18s} | mean {((x.tot - 1) * 100).mean():+.1f}% | sleeves positive {(x.tot > 1).sum()}/{len(x)}", flush=True)


if __name__ == "__main__":
    run()
