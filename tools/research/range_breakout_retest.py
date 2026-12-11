"""Momentum range breakout + retest (12 Dec 2026, Amritpal, from a book page "10 Price Action Trading Setups Based on Math":
"See this for now a new retest strategy").

The setup as drawn, made measurable (daily bars, NSE, same loader / basket / costs as cup_swing_test.py):
  POLE      the close at the start of the range is >= +15% above the lowest low of the 60 sessions before (a strong run into the range)
  RANGE     the last N sessions (N = 15..60, the longest that fits) span <= 20% (top = highest high, bottom = lowest low)
  SQUEEZE   the range's last 10 sessions span <= 60% of the range height and stay above its lower 40% ("volatility contracts near resistance")
  BREAKOUT  first close above the top, on volume >= 1.3x the 50-day average ("breakout volume expands")
  (pilot with the tighter first draft - pole 20% in 40 days, range <= 15%, squeeze 50%, volume 1.5x - found only 4 breakouts in 108 stocks)
  RETEST    within 15 sessions a day whose low comes back to within 1.5% above the top (or dips up to 2% under it) and closes back
            above the top (former resistance holds as support); no close more than 2% under the top before that
  ENTRY     buy-stop 0.15% above the retest day's high, valid 5 sessions; cancelled if the retest low breaks first
  STOP      the retest day's low (risk capped at 10%)
  EXITS     T1  sell all at the measured move (top + range height)
            T1R half at the measured move, rest trails a close below the 20-day EMA
            EMA no target, exit on a close below the 20-day EMA
            ST  no target, Supertrend(10,3) red (the live 9/21 exit)
  Baselines: NORET = buy the breakout day's close-confirmed next open (no retest), stop = range bottom; same exits.
Other markets / weekly bars via UNIV / TF env (wrappers rbr_us, rbr_asx, rbr_crypto, rbr_weekly).
Basket: Rs 5 L, 1% risk, max 20% a stock, 10 open, 0.3% costs. Stop first when a bar touches both. Newest windows first.
PILOT env = 150 stocks."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import cup_swing_test as CS  # noqa: E402
from trend_scan import supertrend  # noqa: E402

EXITS = ("T1", "T1R", "EMA", "ST")
# 12 Dec 2026 ("Where it works then"): same rules on other markets / timeframes. UNIV = NSE | US | ASX | CRYPTO, TF = D | W
MK = (os.environ.get("RBR_MK") or os.environ.get("UNIV") or "NSE").upper(); TF = (os.environ.get("TF") or "D").upper()
SPAN = 0.30 if TF == "W" else 0.20   # weekly bars: a 15-60 week range is naturally wider
LIQ = {"NSE": (1e7, 50), "US": (5e6, 5), "ASX": (1e6, 0.5), "CRYPTO": (5e6, 0)}[MK]
if TF == "W":
    LIQ = (LIQ[0] * 5, LIQ[1])


def setups(o, h, l, c, v):
    """yield (breakout index b, top, bottom, height) for every qualifying breakout"""
    n = len(c); v50 = pd.Series(v).rolling(50).mean().to_numpy(); last = -99
    for b in range(110, n - 2):
        if b - last < 20:
            continue
        best = None
        for N in range(60, 14, -5):
            a = b - N
            top, bot = h[a:b].max(), l[a:b].min()
            if top / bot - 1 > SPAN:
                continue
            best = (a, top, bot); break
        if not best:
            continue
        a, top, bot = best
        if not (c[b] > top and c[b - 1] <= top):
            continue
        if not (np.isfinite(v50[b - 1]) and v[b] >= 1.3 * v50[b - 1]):
            continue
        if a < 60 or c[a] < 1.15 * l[a - 60:a + 1].min():
            continue
        hh = top - bot; w = slice(b - 10, b)
        if h[w].max() - l[w].min() > 0.6 * hh or l[w].min() < bot + 0.4 * hh:
            continue
        last = b
        yield b, a, top, bot, hh


def walk(o, h, l, c, e20, sdir, j0, e, stop, tgt, xr):
    n = len(c); half = False; got = 0.0
    for j in range(j0, n):
        if j > j0 and o[j] <= stop:
            return j, got + (0.5 if half else 1.0) * o[j], "stop"
        if l[j] <= stop:
            return j, got + (0.5 if half else 1.0) * stop, "stop"
        if xr in ("T1", "T1R") and not half:
            hit = o[j] if (j > j0 and o[j] >= tgt) else (tgt if h[j] >= tgt else None)
            if hit is not None:
                if xr == "T1":
                    return j, hit, "target"
                half = True; got = 0.5 * hit; stop = max(stop, e)
        if j + 1 >= n:
            break
        if (xr == "EMA" or (xr == "T1R" and half)) and c[j] < e20[j]:
            return j + 1, got + (0.5 if half else 1.0) * o[j + 1], "20 EMA"
        if xr == "ST" and sdir[j] < 0:
            return j + 1, o[j + 1], "supertrend"
    return n - 1, got + (0.5 if half else 1.0) * c[n - 1], "open"


def trades_for(sym, x):
    o, h, l, c, v = (x[k].to_numpy(float) for k in ("O", "H", "L", "C", "V")); D = x.index; n = len(c)
    val = (x.C * x.V).rolling(20).mean().to_numpy(float)
    e20 = x.C.ewm(span=20, adjust=False).mean().to_numpy(float)
    sdir, _ = supertrend(h, l, c); sdir = np.asarray(sdir, float); out = []
    for b, a, top, bot, hh in setups(o, h, l, c, v):
        if not np.isfinite(val[b]) or val[b] < LIQ[0] or c[b] < LIQ[1]:
            continue
        tgt = top + hh
        base = dict(sym=sym, age=int(b - a), d0=D[b])
        # baseline: no retest, buy next open, stop under the range bottom
        if b + 1 < n and (o[b + 1] - bot) / o[b + 1] <= 0.15 and o[b + 1] > bot:
            e = o[b + 1]
            for xr in EXITS:
                jx, px, why = walk(o, h, l, c, e20, sdir, b + 1, e, bot, tgt if tgt > e else e * 1.0001, xr)
                out.append(dict(base, kind="NORET", xr=xr, d=D[b + 1], dx=D[jx], e=e, stop=bot, x=px, why=why))
        # retest
        r = None
        for j in range(b + 1, min(n - 1, b + 16)):
            if c[j] < top * 0.98:
                break
            if l[j] <= top * 1.015 and l[j] >= top * 0.98 and c[j] > top:
                r = j; break
        if r is None:
            continue
        trig, stop = h[r] * 1.0015, l[r]; fill = None
        for j in range(r + 1, min(n, r + 6)):
            if l[j] <= stop and not (o[j] >= trig):
                break
            if h[j] >= trig:
                fill = (j, max(o[j], trig)); break
        if not fill:
            continue
        j0, e = fill
        if (e - stop) / e > 0.10 or e <= stop:
            continue
        for xr in EXITS:
            t_ = tgt if tgt > e else None
            if xr in ("T1", "T1R") and t_ is None:
                t_ = e * 1.0001
            jx, px, why = walk(o, h, l, c, e20, sdir, j0, e, stop, t_, xr)
            out.append(dict(base, kind="RETEST", xr=xr, d=D[j0], dx=D[jx], e=e, stop=stop, x=px, why=why))
    return out


def bk(S, C, s0):
    try:
        return CS.basket(S, C, s0)
    except Exception:  # noqa: BLE001
        return dict(cagr=None, dd=None, trades=0)


def load():
    if MK == "CRYPTO":
        import yfinance as yf
        sys.path.insert(0, os.path.join(HERE, ".."))
        from public_scan import CRYPTO
        tk = [c_ + "-USD" for c_ in CRYPTO]; d = yf.download(tk, start="2016-01-01", auto_adjust=True, progress=False, group_by="column")
        P = {}
        for t in tk:
            try:
                x = pd.DataFrame({"O": d["Open"][t], "H": d["High"][t], "L": d["Low"][t], "C": d["Close"][t], "V": d["Volume"][t]}).dropna()
            except Exception:  # noqa: BLE001
                continue
            x = x[(x.C > 0) & (x.O > 0)]
            if len(x) > 400:
                x.index = pd.to_datetime(x.index).tz_localize(None); P[t.replace("-USD", "")] = x
        return P
    return CS.AC.load()


def weekly(x):
    w = x.resample("W-FRI").agg({"O": "first", "H": "max", "L": "min", "C": "last", "V": "sum"}).dropna()
    return w[w.V > 0]


def main():
    P = load()
    if TF == "W":
        P = {s_: weekly(x) for s_, x in P.items()}
        P = {s_: x for s_, x in P.items() if len(x) > 150}
    print(f"R| market {MK}, timeframe {'weekly' if TF == 'W' else 'daily'}", flush=True)
    print("R| stocks", len(P), flush=True)
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); C = C[C.notna().mean(axis=1) > 0.3]
    T = []
    for s, x in P.items():
        try:
            T += trades_for(s, x)
        except Exception as ex:  # noqa: BLE001
            print("err", s, ex)
    T = pd.DataFrame(T)
    if T.empty:
        print("R| no trades"); return
    T = T[T.d >= "2016-06-01"]
    T["ret"] = T.x / T.e - 1 - CS.COST; T["R"] = (T.x - T.e) / (T.e - T.stop)
    nb = T[(T.kind == "NORET") & (T.xr == "T1")].shape[0]; nr = T[(T.kind == "RETEST") & (T.xr == "T1")].shape[0]
    print(f"R| breakouts {nb}, of which a retest + entry {nr} ({nr / max(nb, 1) * 100:.0f}%)", flush=True)
    for kind in ("RETEST", "NORET"):
        for xr in EXITS:
            S = T[(T.kind == kind) & (T.xr == xr)]
            st = CS.tstats(S); b = {w: bk(S, C, s0) for w, s0 in CS.WINDOWS}
            why = S.why.value_counts(normalize=True).mul(100).round().astype(int).to_dict()
            yrs = S.groupby(S.d.dt.year).ret.mean().mul(100).round(1).to_dict()
            print(f"R| {kind:6s} exit {xr:4s} | {st} | exits {why}", flush=True)
            print("R|      " + " | ".join(f"{w}: {v['cagr']}%/yr, fall {v['dd']}%, {v['trades']} trades" for w, v in b.items()), flush=True)
            print("R|      avg % a trade by year (newest first): " + ", ".join(f"{k} {v:+.1f}" for k, v in sorted(yrs.items(), reverse=True)), flush=True)


if __name__ == "__main__":
    main()
