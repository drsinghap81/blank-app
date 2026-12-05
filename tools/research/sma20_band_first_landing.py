"""5 Dec 2026 (Amritpal: "we buy on first landing on a zone of 20 sma high low band").
Band = 20-day SMA of the highs (top) and of the lows (bottom). Liquid NSE (Rs 20 cr+/day), daily, 2016 ->, cost 0.4% a round trip.
  reset   : a close below the band bottom (the up-move is over).
  armed   : after a reset, a close above the band top with the 20 SMA of closes rising (above its value 5 bars ago).
  landing : armed, then a bar whose low enters the band (low <= top) while the close holds above the bottom and sits in the upper
            half of the bar. Landing number = 1 for the first since arming, 2 for the next (after another close above the top), ...
Entries : L = buy the landing close; B = buy-stop 0.1% above the landing bar's high within the next 3 bars (stop = the band bottom
          at entry, 1% under it).
Exits   : 5th close | 10th close | trail = first close below the band bottom (max 40 bars; for B also the stop intrabar).
Shortlists: all | Stage 2 (weekly close > rising 30-wk SMA) | held by Momentum | held by 9/21 (ath_confirm_test live route).
Baseline: any 5 / 10-day hold in the same shortlist. Prints R| lines: train 2016-22 / test 2023 -> (test win %), last 12 months."""
import os, sys, time
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402
import ath_confirm_test as AC  # noqa: E402
COST = 0.004
nif = yf.download("^NSEI", start="2014-01-01", auto_adjust=True, progress=False)["Close"].squeeze(); nif.index = pd.to_datetime(nif.index).tz_localize(None)
reg200 = (nif > nif.rolling(200).mean()).to_dict()
tick = list(symbols("NSE").ticker)
if os.environ.get("PILOT"):
    tick = sorted(tick)[:300]
EV, BASE = [], []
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
        if len(x) < 400:
            continue
        x.index = pd.to_datetime(x.index).tz_localize(None); n = len(x)
        o, h, l, c, v = (x[k].values.astype(float) for k in "OHLCV")
        # drop stocks with an unadjusted split / bad tick (one-day move beyond -55% / +60%)
        r1 = c[1:] / c[:-1]
        if ((r1 < 0.45) | (r1 > 1.6)).any():
            continue
        val = (x.C * x.V).rolling(20).mean().values
        top = x.H.rolling(20).mean().values; bot = x.L.rolling(20).mean().values; sm = x.C.rolling(20).mean().values
        wk = x.C.resample("W-FRI").last().dropna(); s30 = wk.rolling(30).mean(); wk_ok = ((wk > s30) & (s30 > s30.shift(4))).values
        wk_idx = np.searchsorted(wk.index.values, x.index.values, side="left") - 1
        st2 = np.array([bool(wk_ok[w]) if w >= 30 else False for w in wk_idx])
        sysk = np.array([""] * n, dtype=object)
        try:
            for tt in AC.trades_for(t.replace(".NS", ""), x, reg200):
                if (tt["sys"] == "tf" and tt["v"] == "B") or (tt["sys"] == "mom" and tt["v"] == "C"):
                    a = x.index.searchsorted(tt["d"]); b = x.index.searchsorted(tt["dx"]); sysk[a:b] = tt["sys"]
        except Exception:  # noqa: BLE001
            pass
        start = max(260, x.index.searchsorted(pd.Timestamp("2015-12-01")))
        for i in range(start, n - 11, 5):
            if val[i] >= 2e8:
                BASE.append(dict(d=x.index[i], st2=st2[i], sysk=sysk[i], r5=c[i + 5] / c[i] - 1 - COST, r10=c[i + 10] / c[i] - 1 - COST))
        armed = False; above = False; k = 0
        for i in range(30, n - 41):
            if c[i] < bot[i]:
                armed = False; above = False; k = 0; continue
            if not armed:
                if c[i] > top[i] and sm[i] > sm[i - 5]:
                    armed = True; above = True; k = 0
                continue
            if c[i] > top[i]:
                above = True
            rng = h[i] - l[i]
            land = above and l[i] <= top[i] and c[i] >= bot[i] and rng > 0 and c[i] >= l[i] + 0.5 * rng and sm[i] > sm[i - 5]
            if not land:
                continue
            k += 1; above = False                        # the next landing needs another close above the top first
            if i < start or val[i] < 2e8:
                continue
            # L: landing close
            tr = None
            for j in range(i + 1, i + 41):
                if c[j] < bot[j]:
                    tr = c[j] / c[i] - 1 - COST; break
            if tr is None:
                tr = c[i + 40] / c[i] - 1 - COST
            row = dict(d=x.index[i], n=min(k, 3), st2=st2[i], sysk=sysk[i], L5=c[i + 5] / c[i] - 1 - COST, L10=c[i + 10] / c[i] - 1 - COST, LT=tr)
            # B: buy-stop above the landing high within 3 bars, stop 1% under the band bottom
            trig = h[i] * 1.001; ent = None
            for j in range(i + 1, i + 4):
                if h[j] >= trig:
                    ent = max(o[j], trig); e = j; break
            if ent is not None:
                stp = bot[e] * 0.99
                def run(maxd, trail):
                    for q in range(e, min(n, e + maxd + 1)):
                        if l[q] <= stp:
                            return (min(o[q], stp) if q > e else stp) / ent - 1 - COST
                        if trail and q > e and c[q] < bot[q]:
                            return c[q] / ent - 1 - COST
                    return c[min(n - 1, e + maxd)] / ent - 1 - COST
                row.update(B5=run(5, False), B10=run(10, False), BT=run(40, True), Brisk=ent / stp - 1)
            EV.append(row)
    print(f"R| loaded {i0 + len(ch)} / {len(tick)}: {len(EV)} landings", flush=True)
D = pd.DataFrame(EV); D = D[D.d >= "2016-01-01"]; B = pd.DataFrame(BASE); B = B[B.d >= "2016-01-01"]
end = D.d.max()


def stat(s, d):
    s = s.dropna(); d = d[s.index]
    a = s[d < "2023-01-01"]; b = s[d >= "2023-01-01"]; r = s[d >= end - pd.Timedelta(days=365)]
    return f"{a.mean() * 100:+.2f} / {b.mean() * 100:+.2f}% ({(b > 0).mean() * 100:.0f}% won) 12m {r.mean() * 100:+.2f}%"


SL = (("all", lambda Z: np.ones(len(Z), bool)), ("Stage 2", lambda Z: Z.st2.values), ("Momentum", lambda Z: (Z.sysk == "mom").values),
      ("9/21", lambda Z: (Z.sysk == "tf").values))
print("R| ===== avg % a trade after costs: train 2016-22 / test 2023-26 (test win rate), last 12 months", flush=True)
for nm, f in SL:
    Bz = B[f(B)]
    print(f"R| {nm:8s} BASELINE any day: 5-day {stat(Bz.r5, Bz.d)} | 10-day {stat(Bz.r10, Bz.d)}", flush=True)
    for k in (1, 2, 3):
        Z = D[(D.n == k)]; Z = Z[f(Z)]
        lab = {1: "1st landing", 2: "2nd landing", 3: "3rd+ landing"}[k]
        print(f"R| {nm:8s} {lab} ({len(Z) / 10.9:.0f}/yr) BUY CLOSE: 5d {stat(Z.L5, Z.d)} | 10d {stat(Z.L10, Z.d)} | trail {stat(Z.LT, Z.d)}", flush=True)
        if "B5" in Z:
            Zb = Z.dropna(subset=["B5"])
            print(f"R| {nm:8s} {lab} ({len(Zb) / 10.9:.0f}/yr) BUY-STOP above high, stop band bottom (median risk {Zb.Brisk.median() * 100:.1f}%): "
                  f"5d {stat(Zb.B5, Zb.d)} | 10d {stat(Zb.B10, Zb.d)} | trail {stat(Zb.BT, Zb.d)}", flush=True)
for nm, f in SL[:3]:
    Z = D[(D.n == 1)]; Z = Z[f(Z)]
    by = Z.groupby(Z.d.dt.year).L10.agg(["mean", "count"])
    print(f"R| {nm} 1st landing, buy close, 10-day, by year: " + ", ".join(f"{y} {r['mean'] * 100:+.2f}% ({int(r['count'])})" for y, r in sorted(by.iterrows(), reverse=True)), flush=True)
