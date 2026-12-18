"""Edge Scout 19 Dec 2026, P1 (Amritpal's request R2): Oliver Velez's published bar patterns on 5 / 15-minute candles
(elephant bar, bull/bear 180, 'twin tower'), rules written from free web material. Public ideas only.

Data (read at run time, never stored in this repo): NSE 1-minute Kite bars in the public GitHub repo nathamlan2020-create/nsedata
(Nifty 2015 ->, 33 large stocks Feb 2015 - 19 Oct 2026), index 1-minute bars in technovusin/nifty50- and banknifty-historical-data
(to Dec 2026); Binance spot 5-minute (2020 ->). Index closes are checked against Yahoo.
Entry: buy-stop at the signal bar's high, next bar only. Stop: bar (A) or two-bar (B, C) low. Exit: 2R target, or next open after a
close back through SMA20. NSE flat at 15:15; crypto out after 24 h. Bars touching stop and target count as the stop.
Baseline: same symbol / period / time of day / side / % stop / exit on a random other day. Prints R| lines."""
import io
import os
import sys
import urllib.request
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
PILOT = os.environ.get("PILOT") == "1"
KITE = "https://raw.githubusercontent.com/nathamlan2020-create/nsedata/main/intraday/"
STK = ("RELIANCE HDFCBANK ICICIBANK BHARTIARTL INFY LT ITC TCS SBIN AXISBANK ADANIENT APOLLOHOSP KOTAKBANK MM HINDUNILVR BAJFINANCE SUNPHARMA "
       "MARUTI HCLTECH NTPC ULTRACEMCO TITAN ASIANPAINT BAJAJFINSV CIPLA COALINDIA DRREDDY GRASIM HINDALCO JSWSTEEL ONGC POWERGRID TATASTEEL").split()
T23 = pd.Timestamp("2023-01-01")


def get(u):
    for k in range(3):
        try:
            return urllib.request.urlopen(u, timeout=120).read()
        except Exception as e:  # noqa: BLE001
            err = e
    raise err


def kite(path):
    x = pd.read_csv(io.BytesIO(get(KITE + path)), compression="gzip", parse_dates=["date"]).set_index("date")
    if x.index.tz is not None:
        x.index = x.index.tz_localize(None)
    x = x[["open", "high", "low", "close"]].astype(float); x.columns = list("ohlc")
    return x[(x > 0).all(axis=1)]


def techno(repo, pre):
    out = []
    for y in range(2017 if pre == "NIFTY50" else 2021, 2027):
        fs = [f"{pre}_1min_{y}.csv"] if y < 2026 else [f"{pre}_1min_{y}-{m:02d}.csv" for m in range(1, 13)]
        for f in fs:
            try:
                out.append(pd.read_csv(io.BytesIO(get(f"https://raw.githubusercontent.com/technovusin/{repo}/HEAD/1min/{y}/{f}"))))
            except Exception as e:  # noqa: BLE001
                print("R| missing", f, str(e)[:60], flush=True)
    x = pd.concat(out); x.index = pd.to_datetime(x.Timestamp); x = x[["Open", "High", "Low", "Close"]].astype(float); x.columns = list("ohlc")
    return x[(x > 0).all(axis=1)]


def bars(x, tf, nse):
    if nse:
        t = x.index.hour * 60 + x.index.minute
        x = x[(t >= 555) & (t < 930)]
    x = x[~x.index.duplicated()].sort_index()
    y = x.resample(f"{tf}min", offset="15min" if tf == 60 and nse else None).agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()
    return y


def arrays(y):
    o, h, l, c = (y[k].to_numpy() for k in "ohlc")
    s20 = pd.Series(c).rolling(20).mean().to_numpy(); s200 = pd.Series(c).rolling(200).mean().to_numpy()
    atr = pd.Series(h - l).rolling(20).mean().shift(1).to_numpy()
    day = y.index.normalize().asi8; mins = (y.index.hour * 60 + y.index.minute).to_numpy()
    return dict(o=o, h=h, l=l, c=c, s20=s20, s200=s200, atr=atr, day=day, mins=mins, idx=y.index)


def flip(A):
    B = dict(A); B["o"], B["c"] = -A["o"], -A["c"]; B["h"], B["l"] = -A["l"], -A["h"]; B["s20"], B["s200"] = -A["s20"], -A["s200"]
    return B


def signals(A, pat, k):
    """long-side signals on (possibly mirrored) arrays -> index, trigger, stop"""
    o, h, l, c, s, S, a = (A[x] for x in ("o", "h", "l", "c", "s20", "s200", "atr"))
    r = h - l
    with np.errstate(invalid="ignore"):
        if pat == "A":
            m = (s > S) & (r >= k * a) & (c > o) & ((c - o) >= 0.7 * r) & (l <= s + 0.25 * a) & (c > s)
            st = l
        else:
            po, pc, pr, pl = (np.r_[np.nan, z[:-1]] for z in (o, c, r, l)); pa = np.r_[np.nan, a[:-1]]
            pd_ = np.r_[0, A["day"][:-1]]
            two = np.minimum(l, pl)
            m = (pc < po) & (pr >= pa) & (c > o) & (c >= po) & (r >= k * a) & ((pd_ == A["day"]) | A["crypto"])
            if pat == "B":
                m &= (s > S) & (two <= s + 0.25 * a) & (c > s)
            else:
                m &= ((c - o) > (po - pc)) & (s < np.r_[[np.nan] * 5, s[:-5]]) & (c <= s - a)
            st = two
    i = np.where(m & np.isfinite(a) & np.isfinite(S))[0]
    return i, h[i], st[i]


def walk(A, j, e, stop, ex, armed, maxb):
    """position opened in bar j at e (long, possibly mirrored prices). returns exit bar, price"""
    o, h, l, c, s, day, mins = (A[x] for x in ("o", "h", "l", "c", "s20", "day", "mins")); n = len(c)
    R = e - stop; tg = e + 2 * R if ex == "2R" else np.inf
    for q in range(j, min(j + maxb, n)):
        if q > j:
            if not A["crypto"] and day[q] != day[j]:
                return q - 1, c[q - 1]
            if not A["crypto"] and mins[q] >= 915:
                return q, o[q]
            if o[q] <= stop:
                return q, o[q]
            if o[q] >= tg:
                return q, o[q]
        if l[q] <= stop:
            return q, stop
        if h[q] >= tg:
            return q, tg
        if ex == "trail":
            if c[q] > s[q]:
                armed = True
            elif armed and c[q] < s[q]:
                if q + 1 < n and (A["crypto"] or day[q + 1] == day[j]):
                    return q + 1, o[q + 1]
                return q, c[q]
    q = min(j + maxb, n) - 1
    return q, c[q]


def run(sym, A, pat, k, ex, tf, cost, rng):
    """cost(price) -> cost in price units for a round trip. returns list of dict rows"""
    out = []
    maxb = 1440 // tf if A["crypto"] else 10 ** 6
    per = np.where(A["idx"] < T23, 0, 1)
    slot = {}
    if "slots" not in A:
        for p in (0, 1):
            for m in np.unique(A["mins"]):
                slot[(p, m)] = np.where((per == p) & (A["mins"] == m) & np.isfinite(A["s200"]))[0]
        A["slots"] = slot
    cand = []
    for side in (1, -1):
        B = A if side > 0 else A["flip"]
        i, tr, st = signals(B, pat, k)
        cand += [(a, side, b, c) for a, b, c in zip(i, tr, st)]
    cand.sort(); busy = -1; n = len(A["c"])
    for i, side, tr, st in cand:
        j = i + 1
        if i < busy or j >= n:                    # one position at a time (signal bar must close after the last exit bar began)
            continue
        if not A["crypto"] and (A["day"][j] != A["day"][i] or not 570 <= A["mins"][j] <= 885):
            continue
        B = A if side > 0 else A["flip"]
        if B["h"][j] <= tr or tr - st <= 0:
            continue
        e = max(B["o"][j], tr); R = e - st
        q, px = walk(B, j, e, st, ex, pat != "C", maxb)
        g = (px - e) / R; kR = cost(abs(e)) / R
        S = A["slots"][(per[j], A["mins"][j])]; rn = np.nan
        if len(S) > 20:
            jj = int(rng.choice(S)); ee = B["o"][jj]; RR = R / abs(e) * abs(ee)
            q2, p2 = walk(B, jj, ee, ee - RR, ex, False, maxb); rn = (p2 - ee) / RR - cost(abs(ee)) / RR
        out.append((A["idx"][j], A["idx"][q], sym, side, g, g - kR, rn, R / abs(e) * 100))
        busy = q
    return out


def line(lab, T, end):
    T = T.sort_values("x"); out = []
    for nm, p in (("TRAIN", T[T.t < T23]), ("TEST", T[T.t >= T23]), ("L12", T[T.t >= end - pd.Timedelta(days=365)])):
        if len(p) < 5:
            out.append(f"{nm} n {len(p)}"); continue
        cum = p.net.cumsum().to_numpy(); dd = (cum - np.maximum.accumulate(np.r_[0, cum])[1:]).min()
        yrs = max((p.t.max() - p.t.min()).days / 365.25, 0.25); run = mx = 0
        for v in p.net:
            run = run + 1 if v < 0 else 0; mx = max(mx, run)
        out.append(f"{nm} n {len(p)} win {(p.net > 0).mean() * 100:.0f}% gross {p.gross.mean():+.3f}R net {p.net.mean():+.3f}R rand {p.rnd.mean():+.3f}R "
                   f"R/yr {p.net.sum() / yrs:+.0f} dd {dd:.0f}R r/dd {p.net.sum() / yrs / abs(dd) if dd < 0 else 9:.2f} run {mx}")
    ys = " ".join(f"{y}:{v:+.2f}" for y, v in sorted(T.groupby(T.t.dt.year).net.mean().items(), reverse=True))
    print(f"R| {lab:32s} | " + " | ".join(out) + f" | stop {T.risk.median():.2f}% | avgR by yr {ys}", flush=True)


def main():
    from intraday_three import binance
    import yfinance as yf
    rng = np.random.default_rng(7); G = {}
    n1 = kite("index_1min/nifty50_1min_kite_2015-2026.csv.gz"); n2 = techno("nifty50-historical-data", "NIFTY50")
    nif = pd.concat([n1, n2[n2.index > n1.index[-1]]]); bn = techno("banknifty-historical-data", "BANKNIFTY")
    for nm, x, y in (("NIFTY kite", n1, "^NSEI"), ("NIFTY techno", n2, "^NSEI"), ("BANKNIFTY", bn, "^NSEBANK")):
        d = yf.download(y, start="2015-01-01", auto_adjust=False, progress=False)["Close"].squeeze(); d.index = pd.to_datetime(d.index).tz_localize(None)
        z = x[x.index.hour * 60 + x.index.minute < 930].c.groupby(x[x.index.hour * 60 + x.index.minute < 930].index.normalize()).last()
        j = pd.concat([z, d], axis=1).dropna(); e = (j.iloc[:, 0] / j.iloc[:, 1] - 1).abs() * 100
        print(f"R| data check {nm}: {len(z)} days {z.index[0].date()}..{z.index[-1].date()}; vs Yahoo close: median diff {e.median():.3f}% , days > 0.5%: {(e > .5).sum()} of {len(e)}", flush=True)
    G["NIFTY"] = [("NIFTY", nif, True, lambda p: 0.0002 * p + 1)]
    G["BANKNIFTY"] = [("BANKNIFTY", bn, True, lambda p: 0.0002 * p + 3)]
    st = []
    for s in (STK[:4] if PILOT else STK):
        try:
            st.append((s, kite(f"stocks_1min/kite_2015-2026/{s}.csv.gz"), True, lambda p: 0.001 * p + 0.10))
        except Exception as e:  # noqa: BLE001
            print("R| missing stock", s, str(e)[:60], flush=True)
    print(f"R| stocks loaded {len(st)}: {st[0][1].index[0]}..{st[0][1].index[-1]}", flush=True)
    G["STOCKS"] = st
    cr = []
    for s in ("BTCUSDT", "ETHUSDT"):
        x = binance(s, start=date(2022, 1, 1) if PILOT else date(2020, 1, 1)); x = x[["Open", "High", "Low", "Close"]]; x.columns = list("ohlc")
        cr.append((s, x, False, lambda p: 0.0015 * p))
    G["CRYPTO"] = cr
    cols = ["t", "x", "sym", "side", "gross", "net", "rnd", "risk"]; picks = {}; P = {}
    for g, L in G.items():
        for tf in (5, 15, 60):
            P[g, tf] = []
            for s, x, nse, cost in L:
                A = arrays(bars(x, tf, nse)); A["crypto"] = not nse; A["flip"] = flip(A); P[g, tf].append((s, A, cost))

    def go(g, pat, tf, ex, k):
        r = []
        for s, A, cost in P[g, tf]:
            r += run(s, A, pat, k, ex, tf, cost, rng)
        return pd.DataFrame(r, columns=cols)
    for g in G:
        best = None; end = max(A["idx"][-1] for _, A, _ in P[g, 5])
        for pat in "ABC":
            for tf in (5, 15):
                for ex in ("2R", "trail"):
                    T = go(g, pat, tf, ex, 1.5)
                    if not len(T):
                        print(f"R| {g} {pat} {tf}m {ex}: no trades"); continue
                    line(f"{g} {pat} {tf}m {ex}", T, end)
                    tr = T[T.t < T23]
                    if len(tr) >= 100 and (best is None or tr.net.mean() > best[0]):
                        best = (tr.net.mean(), pat, tf, ex)
        picks[g] = best
        print(f"R| PICK {g}: {best}", flush=True)
    for g in G:
        b = picks["NIFTY"] if g == "BANKNIFTY" else picks[g]
        if b is None:
            continue
        _, pat, tf, ex = b; end = max(A["idx"][-1] for _, A, _ in P[g, 5])
        for k in (1.25, 1.5, 2.0):
            line(f"CHECK {g} {pat} {tf}m {ex} k{k}", go(g, pat, tf, ex, k), end)
        T = go(g, pat, tf, ex, 1.5)
        for sd in (1, -1):
            line(f"CHECK {g} {pat} {tf}m {ex} side {sd:+d}", T[T.side == sd], end)
        for o in G:
            if o != g:
                line(f"CHECK {g} pick on {o}", go(o, pat, tf, ex, 1.5), max(A["idx"][-1] for _, A, _ in P[o, 5]))
        line(f"INFO {g} {pat} 60m {ex}", go(g, pat, 60, ex, 1.5), end)


if __name__ == "__main__":
    main()
