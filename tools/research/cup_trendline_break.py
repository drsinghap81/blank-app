"""6 Dec 2026 (Amritpal, KAPSTON / WOCKPHARMA / GREAVESCOT / PARAGMILK charts: "In all our buys there was an early entry setup, see
the trend line in the cups. Can you identify these when trendline breaks and trade?").
Point in time, completed candles only, liquid NSE (Rs 20 cr+/day), 2016 ->, cost 0.4% a round trip.
CUP (daily): anchor A = the highest high of the last 252 sessions (at least 20 sessions old) with no higher high since; the low since A
  is >= 15% under A's high (weekly: 156 weeks, >= 20 weeks old, >= 20% deep).
TRENDLINE: from A's high through a later confirmed pivot high B (5 bars each side; weekly 3) that is lower than A, such that every
  CLOSE from A up to yesterday stays at or under the line (wicks may poke through). The latest such B is used (the line a chartist draws
  through the last lower high).
BREAK: a close above the line while still under A's high (inside the cup). One signal per cup.
ENTRY next open. STOP the lowest low of the last 10 bars (weekly 4), skipped if more than 12% (weekly 20%) away.
EXITS: T20 = first close below the 20 SMA (weekly 10-week), max 120 bars | 2R target or stop | close after 20 and 60 bars.
Also: % of breaks that reach A's high (the rim) within 60 bars, and the same exits for the classic RIM breakout (close above A's high)
for comparison. Filters: above a rising 20 SMA, volume >= 1.5 x the 50-bar average, both.
R| lines: trades/yr, win %, avg R / avg %, train 2016-22 / test 2023 ->, last 12 months."""
import os, sys, time
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402
COST = 0.004
tick = list(symbols("NSE").ticker)
if os.environ.get("PILOT"):
    tick = sorted(tick)[:300]
EV = []
CFG = {"D": dict(look=252, minage=20, depth=0.85, k=5, stopn=10, maxrisk=0.12, sma=20), "W": dict(look=156, minage=20, depth=0.80, k=3, stopn=4, maxrisk=0.20, sma=10)}


def trades(sym, x, tf):
    C = CFG[tf]; o, h, l, c, v = (x[k].values.astype(float) for k in "OHLCV"); n = len(c); idx = x.index
    sma = x.C.rolling(C["sma"]).mean().values; vav = x.V.rolling(50).mean().values; K = C["k"]
    piv = np.zeros(n, bool)
    for j in range(K, n - K):
        if h[j] == h[j - K:j + K + 1].max():
            piv[j] = True
    A = -1; lines = []; done = set(); rim_done = set()
    start = idx.searchsorted(pd.Timestamp("2016-01-01"))

    def run(t, kind, line_val, a):
        if t + 1 >= n:
            return
        e = o[t + 1]; stp = l[max(0, t - C["stopn"] + 1):t + 1].min()
        if not (stp < e) or (e - stp) / e > C["maxrisk"]:
            return
        R = e - stp
        res = {}
        # 2R / stop
        r2 = None
        for k in range(t + 1, min(n, t + 121)):
            if l[k] <= stp:
                r2 = -1.0; break
            if h[k] >= e + 2 * R:
                r2 = 2.0; break
        if r2 is None:
            r2 = (c[min(n - 1, t + 120)] - e) / R
        # trail: close below the SMA, or the stop
        tr = None
        for k in range(t + 1, min(n, t + 121)):
            if l[k] <= stp:
                tr = (min(o[k], stp) - e) / e; break
            if k > t + 1 and c[k] < sma[k]:
                tr = (c[k] - e) / e; break
        if tr is None:
            tr = (c[min(n - 1, t + 120)] - e) / e
        rim = bool(h[t + 1:min(n, t + 61)].max(initial=0) >= h[a]) if kind == "line" else None
        EV.append(dict(sym=sym, tf=tf, kind=kind, d=idx[t + 1], r2=r2 - COST * e / R, tr=tr - COST, risk=R / e,
                       f20=(c[min(n - 1, t + 20)] / e - 1 - COST), f60=(c[min(n - 1, t + 60)] / e - 1 - COST), rim=rim,
                       up=bool(np.isfinite(sma[t]) and c[t] > sma[t] and sma[t] > sma[max(0, t - 5)]), vol=bool(np.isfinite(vav[t]) and v[t] >= 1.5 * vav[t])))

    for t in range(max(C["look"], 60), n - 1):
        w0 = t - C["look"]; seg = h[w0:t - C["minage"] + 1]
        a = w0 + int(seg.argmax())
        if h[a:t].max() > h[a]:               # a higher high since (up to yesterday): not a cup
            a = -1
        if a != A:
            A = a; lines = []
        if A < 0 or l[A:t].min() > C["depth"] * h[A]:
            continue
        # a pivot confirmed today (B = t - K)
        b = t - K
        if b > A + K and piv[b] and h[b] < h[A]:
            xs = np.arange(A + 1, t)
            Lv = h[A] + (h[b] - h[A]) * (xs - A) / (b - A)
            if len(xs) and (c[A + 1:t] <= Lv + 1e-9).all():
                lines.append(b)
        lines = [bb for bb in lines if c[t - 1] <= h[A] + (h[bb] - h[A]) * (t - 1 - A) / (bb - A) + 1e-9]
        if t >= start and lines and A not in done:
            bb = lines[-1]; Lt = h[A] + (h[bb] - h[A]) * (t - A) / (bb - A)
            if c[t] > Lt and c[t] < h[A]:
                done.add(A); run(t, "line", Lt, A)
        if t >= start and A not in rim_done and c[t] > h[A] and c[t - 1] <= h[A]:
            rim_done.add(A); run(t, "rim", h[A], A)


for i0 in range(0, len(tick), 150):
    ch = tick[i0:i0 + 150]; d = None
    for _ in range(3):
        try:
            d = yf.download(ch, start="2014-01-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
        except Exception:  # noqa: BLE001
            time.sleep(15)
    if d is None or d.empty:
        continue
    for t in ch:
        try:
            x = pd.DataFrame({"O": d["Open"][t], "H": d["High"][t], "L": d["Low"][t], "C": d["Close"][t], "V": d["Volume"][t]}).dropna()
        except Exception:  # noqa: BLE001
            continue
        x = x[(x.C > 0) & (x.O > 0)]
        if len(x) < 500:
            continue
        x.index = pd.to_datetime(x.index).tz_localize(None)
        r1 = x.C.values[1:] / x.C.values[:-1]
        if ((r1 < 0.45) | (r1 > 1.6)).any():
            continue
        if (x.C * x.V).rolling(20).mean().iloc[-250:].median() < 2e8:
            continue
        sym = t.replace(".NS", "")
        trades(sym, x, "D")
        w = x.resample("W-FRI").agg(dict(O="first", H="max", L="min", C="last", V="sum")).dropna()
        trades(sym, w, "W")
    print(f"R| loaded {i0 + len(ch)} / {len(tick)}: {len(EV)} events", flush=True)

D = pd.DataFrame(EV)
if not len(D):
    print("R| no events", flush=True); sys.exit()
end = D.d.max(); yrs = (end - pd.Timestamp("2016-01-01")).days / 365.25


def line(Z, lab):
    if not len(Z):
        print(f"R| {lab}: none", flush=True); return
    a = Z[Z.d < "2023-01-01"]; b = Z[Z.d >= "2023-01-01"]; r = Z[Z.d >= end - pd.Timedelta(days=365)]
    rim = f" | reached the rim in 60 bars {Z.rim.mean() * 100:.0f}%" if Z.rim.notna().any() else ""
    print(f"R| {lab} | {len(Z) / yrs:.0f}/yr, median risk {Z.risk.median() * 100:.1f}% | 2R: won {(Z.r2 > 0).mean() * 100:.0f}% avg {Z.r2.mean():+.2f}R "
          f"(train {a.r2.mean():+.2f} / test {b.r2.mean():+.2f}, 12m {r.r2.mean():+.2f}) | SMA trail avg {Z.tr.mean() * 100:+.2f}% (train {a.tr.mean() * 100:+.2f} / test {b.tr.mean() * 100:+.2f}, 12m {r.tr.mean() * 100:+.2f}) won {(Z.tr > 0).mean() * 100:.0f}%"
          f" | 20 bars {Z.f20.mean() * 100:+.2f}% | 60 bars {Z.f60.mean() * 100:+.2f}%{rim}", flush=True)


for tf, nm in (("D", "DAILY"), ("W", "WEEKLY")):
    print(f"R| ===== {nm} cups (2016 ->, liquid NSE)", flush=True)
    for kind, kn in (("line", "TRENDLINE break (early)"), ("rim", "RIM breakout (classic)")):
        Z = D[(D.tf == tf) & (D.kind == kind)]
        line(Z, f"{nm} {kn} | all")
        line(Z[Z.up.values], f"{nm} {kn} | above a rising SMA")
        line(Z[Z.vol.values], f"{nm} {kn} | volume >= 1.5x")
        line(Z[(Z.up & Z.vol).values], f"{nm} {kn} | both")
for tf in ("D", "W"):
    Z = D[(D.tf == tf) & (D.kind == "line")]
    by = Z.groupby(Z.d.dt.year).tr.agg(["mean", "count"])
    print(f"R| {tf} trendline break, SMA trail by year: " + ", ".join(f"{y} {r['mean'] * 100:+.1f}% ({int(r['count'])})" for y, r in sorted(by.iterrows(), reverse=True)), flush=True)
