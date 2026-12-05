"""6 Dec 2026 (Amritpal: "backtest a breakout fail strategy. If the next candle of the breakout candle closes below the breakout candle
low, I will treat it as a breakout failure and sell on next followup candle if that cross low of the red candle, keep SL above the high
of the previous red candle or breakout candle whichever is higher and go for 1:2, 1:3 first ... day cup, week cup, monthly cup, tight
breakout etc.").
Breakouts (point in time, completed candles only):
  day cup   : daily close above the highest close of the prior >= 20 sessions' ATH, with a dip >= 15% in between (as the live Daily cup)
  week cup  : weekly close above the old all-time-high weekly close set >= 26 weeks earlier, dip >= 20% in between (Weekly cup)
  month ATH : monthly close above the old ATH monthly close set >= 24 months earlier (Momentum's trigger)
  tight     : daily close above the 20-day high after a 20-day range <= 10% of price (tight base)
Failure  : the NEXT candle (F) closes below the breakout candle's (B) low.
Entry    : SHORT with a sell-stop at F's low on the candle after F only (variant: within 3 candles); fill at min(open, F low).
Stop     : max(F high, B high). Targets 1:2 / 1:3 (stop first if both in one candle); out after 20 candles otherwise.
Universe : liquid NSE (Rs 20 cr+/day), 2016 -> ; F&O stocks shown apart (an overnight stock short in India needs the future).
Costs    : 0.2% a round trip (futures). R| lines: trades/yr, win %, avg R, R/yr, worst run, last 12 m, by year, train 2016-22 / test 2023+."""
import os, sys, time
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402
COST = 0.002
FNO = set(pd.read_csv(os.path.join(HERE, "..", "..", "data", "universe", "fno_stocks.csv")).Symbol)
tick = list(symbols("NSE").ticker)
if os.environ.get("PILOT") or os.environ.get("FNO_ONLY", "1") == "1":     # 6 Dec 2026 (Amritpal: "pilot test on fno stocks")
    tick = [t for t in tick if t.replace(".NS", "") in FNO]
TR = []


def bars(x, rule):
    if rule == "D":
        return x
    return x.resample(rule).agg(dict(O="first", H="max", L="min", C="last", V="sum")).dropna()


def breakouts(b, kind):
    c = b.C.values; h = b.H.values; n = len(c); out = np.zeros(n, bool)
    if kind in ("day", "week", "month"):
        gap, dip = {"day": (20, 0.85), "week": (26, 0.80), "month": (24, 1.0)}[kind]
        pm = -1
        for i in range(1, n):
            if pm < 0 or c[i - 1] >= c[pm]:
                pm = i - 1
            if c[i] > c[pm] and i - pm >= gap and c[pm:i].min() <= dip * c[pm]:
                out[i] = True
    else:
        hh = pd.Series(h).rolling(20).max().shift(1).values; ll = pd.Series(b.L.values).rolling(20).min().shift(1).values
        ok = (hh - ll) / c <= 0.10
        out = (c > hh) & ok
        out[:21] = False
    return out


def run(sym, b, kind, fno, maxn):
    o, h, l, c = (b[k].values.astype(float) for k in "OHLC"); n = len(c); idx = b.index
    B = breakouts(b, kind); i = 1
    # 6 Dec 2026 (Amritpal: "even if stock is trading below 200 sma and in downtrend?"): the long average of the breakout's own candles
    # (200 days / 40 weeks / 10 months) and its slope over ~1 month (20 days / 4 weeks / 1 month)
    nL, nS = {"day": (200, 20), "tight": (200, 20), "week": (40, 4), "month": (10, 1)}[kind]
    sma = b.C.rolling(nL).mean().values
    while i < n - 3:
        if not B[i] or idx[i] < pd.Timestamp("2016-01-01"):
            i += 1; continue
        f = i + 1
        if not c[f] < l[i]:
            i += 1; continue
        trig = l[f]; stp = max(h[f], h[i]); e = None
        for k in range(f + 1, min(n, f + 1 + maxn)):
            if h[k] >= stp and l[k] > trig:
                break                                    # the stop side traded first: no entry
            if l[k] < trig:
                e = min(o[k], trig); ek = k; break
        if e is None or stp <= e:
            i = f + 1; continue
        risk = stp - e
        if risk / e > 0.25:
            i = f + 1; continue
        res = {}
        for rr in (2, 3):
            tg = e - rr * risk; R = None
            for k in range(ek, min(n, ek + 21)):
                if h[k] >= stp:
                    R = -1.0; break
                if l[k] <= tg and k > ek or (k == ek and c[k] <= tg):
                    R = float(rr); break
            if R is None:
                kx = min(n - 1, ek + 20); R = (e - c[kx]) / risk
            res[rr] = R - COST * e / risk
        below = bool(np.isfinite(sma[i]) and c[i] < sma[i]); falling = bool(i >= nS and np.isfinite(sma[i - nS]) and sma[i] < sma[i - nS])
        TR.append(dict(sym=sym, kind=kind, maxn=maxn, d=idx[ek], fno=fno, r2=res[2], r3=res[3], risk=risk / e, below=below, falling=falling))
        i = ek + 1


for i0 in range(0, len(tick), 150):
    ch = tick[i0:i0 + 150]; d = None
    for _ in range(3):
        try:
            d = yf.download(ch, start="2005-01-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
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
        if len(x) < 600:
            continue
        x.index = pd.to_datetime(x.index).tz_localize(None)
        r1 = x.C.values[1:] / x.C.values[:-1]
        if ((r1 < 0.45) | (r1 > 1.6)).any():
            continue
        val = (x.C * x.V).rolling(20).mean()
        if val.iloc[-250:].median() < 2e8:
            continue
        sym = t.replace(".NS", ""); fno = sym in FNO
        for kind, rule in (("day", "D"), ("tight", "D"), ("week", "W-FRI"), ("month", "ME")):
            b = bars(x, rule)
            for maxn in (1, 3):
                run(sym, b, kind, fno, maxn)
    print(f"R| loaded {i0 + len(ch)} / {len(tick)}: {len(TR)} trades", flush=True)

D = pd.DataFrame(TR)
if not len(D):
    print("R| no trades", flush=True); sys.exit()
end = D.d.max(); yrs = (end - pd.Timestamp("2016-01-01")).days / 365.25


def line(Z, lab):
    if not len(Z):
        print(f"R| {lab}: no trades", flush=True); return
    out = []
    for rr in ("r2", "r3"):
        r = Z.sort_values("d")[rr]; eq = r.cumsum().values; dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
        a = Z[Z.d < "2023-01-01"][rr]; b = Z[Z.d >= "2023-01-01"][rr]; rc = Z[Z.d >= end - pd.Timedelta(days=365)][rr]
        out.append(f"1:{rr[1]} won {(r > 0).mean() * 100:.0f}% avg {r.mean():+.2f}R {r.sum() / yrs:+.0f}R/yr worst run {dd:+.0f}R "
                   f"train {a.mean():+.2f} / test {b.mean():+.2f}R, 12m {rc.sum():+.0f}R ({len(rc)})")
    print(f"R| {lab} | {len(Z) / yrs:.0f}/yr, median risk {Z.risk.median() * 100:.1f}% | " + " || ".join(out), flush=True)


print("R| ===== breakout-failure SHORT, liquid NSE 2016 ->, 0.2% costs", flush=True)
for kind in ("day", "tight", "week", "month"):
    for maxn in (1, 3):
        Z = D[(D.kind == kind) & (D.maxn == maxn)]
        lab = f"{kind:5s} entry {'next candle' if maxn == 1 else 'within 3'}"
        line(Z, lab + " | all liquid"); line(Z[Z.fno], lab + " | F&O only")
print("R| ===== trend filters at the breakout candle (entry next candle): below the 200-day (40-week / 10-month) average, average falling", flush=True)
for kind in ("day", "tight", "week", "month"):
    Z = D[(D.kind == kind) & (D.maxn == 1)]
    for lab, m in (("above the average", ~Z.below), ("BELOW the average", Z.below), ("average FALLING", Z.falling),
                   ("BELOW and FALLING (downtrend)", Z.below & Z.falling), ("above and rising", ~Z.below & ~Z.falling)):
        line(Z[m.values], f"{kind:5s} {lab}")
for kind in ("day", "tight", "week", "month"):
    Z = D[(D.kind == kind) & (D.maxn == 1)]
    by = Z.groupby(Z.d.dt.year).r2.agg(["sum", "count"])
    print(f"R| {kind} next candle, 1:2 by year: " + ", ".join(f"{y} {r['sum']:+.0f}R ({int(r['count'])})" for y, r in sorted(by.iterrows(), reverse=True)), flush=True)
