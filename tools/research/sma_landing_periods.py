"""5 Dec 2026 (Amritpal: "Can you try landings on 30, 44, 50 sma too"). Same landing as claude/sma20-landing-swing-test.md, for SMA 20 / 30 /
44 / 50: SMA rising (above its value 5 bars ago), low <= SMA x 1.01, close >= SMA x 0.99, close in the upper half of the bar, a push before it
(highest high of the last 20 bars >= SMA x 1.05). One landing per stock per 5 bars. Liquid NSE (Rs 20 cr+/day), 2016 ->, cost 0.4%.
Buy the landing close; exits: X5 = 5th close, X10 = 10th close, XS = a close 3% under the SMA or the 20th close.
Shortlists: all | Stage 2 (weekly close > rising 30-wk SMA) | held by Momentum | held by 9/21 (ath_confirm_test live route).
Baselines: any 5 / 10-day hold inside the same shortlist. Train 2016-22 / test 2023 ->, last 12 months."""
import os, sys, time
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402
import ath_confirm_test as AC  # noqa: E402
COST = 0.004; PER = (20, 30, 44, 50)
if os.environ.get("BAND"):     # 5 Dec 2026 (Amritpal: "Keep a 20 sma low high band"): 20 SMA of the lows / highs band vs the close-SMA line
    PER = ("line", "band", "band_low")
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
        val = (x.C * x.V).rolling(20).mean().values; hh20 = x.H.rolling(20).max().values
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
        for P in PER:
            pp = P if isinstance(P, int) else 20
            sm = x.C.rolling(pp).mean().values; last = -99
            sH = x.H.rolling(20).mean().values; sL = x.L.rolling(20).mean().values
            for i in range(start, n - 21):
                if val[i] < 2e8 or i - last < 5 or not sm[i] > sm[i - 5]:
                    continue
                rng = h[i] - l[i]
                if P == "band":            # the low enters the band (<= 20 SMA of highs), the close holds above the 20 SMA of lows
                    ok = l[i] <= sH[i] and c[i] >= sL[i] and hh20[i - 1] >= sH[i] * 1.04
                elif P == "band_low":      # the low reaches the band's lower edge (+1%), close holds above it
                    ok = l[i] <= sL[i] * 1.01 and c[i] >= sL[i] * 0.99 and hh20[i - 1] >= sH[i] * 1.04
                else:
                    ok = l[i] <= sm[i] * 1.01 and c[i] >= sm[i] * 0.99 and hh20[i - 1] >= sm[i] * 1.05
                if not (ok and rng > 0 and c[i] >= l[i] + 0.5 * rng):
                    continue
                last = i; xs = None
                for k in range(i + 1, i + 21):
                    if c[k] < sm[k] * 0.97:
                        xs = c[k] / c[i] - 1 - COST; break
                if xs is None:
                    xs = c[i + 20] / c[i] - 1 - COST
                EV.append(dict(P=P, d=x.index[i], st2=st2[i], sysk=sysk[i], X5=c[i + 5] / c[i] - 1 - COST, X10=c[i + 10] / c[i] - 1 - COST, XS=xs))
    print(f"R| loaded {i0 + len(ch)} / {len(tick)}: {len(EV)} landings", flush=True)
D = pd.DataFrame(EV); D = D[D.d >= "2016-01-01"]; B = pd.DataFrame(BASE); B = B[B.d >= "2016-01-01"]
end = D.d.max()
def stat(s, d):
    a = s[d < "2023-01-01"]; b = s[d >= "2023-01-01"]; r = s[d >= end - pd.Timedelta(days=365)]
    return f"{a.mean() * 100:+.2f} / {b.mean() * 100:+.2f}% ({(b > 0).mean() * 100:.0f}% won) 12m {r.mean() * 100:+.2f}%"
SL = (("all", lambda Z: np.ones(len(Z), bool)), ("Stage 2", lambda Z: Z.st2.values), ("Momentum", lambda Z: (Z.sysk == "mom").values), ("9/21", lambda Z: (Z.sysk == "tf").values))
print("R| ===== avg % a trade after costs: train 2016-22 / test 2023-26 (test win rate), last 12 months", flush=True)
for nm, f in SL:
    Bz = B[f(B)]
    print(f"R| {nm:8s} BASELINE any day: 5-day {stat(Bz.r5, Bz.d)} | 10-day {stat(Bz.r10, Bz.d)}", flush=True)
    for P in PER:
        Z = D[(D.P == P)]; Z = Z[f(Z)]
        print(f"R| {nm:8s} SMA {P} landings ({len(Z) / 10.9:.0f}/yr): 5-day {stat(Z.X5, Z.d)} | 10-day {stat(Z.X10, Z.d)} | "
              f"until 3% under SMA (max 20d) {stat(Z.XS, Z.d)}", flush=True)
for P in PER:
    Z = D[(D.P == P) & (D.sysk == "mom")]
    by = Z.groupby(Z.d.dt.year).X10.agg(["mean", "count"])
    print(f"R| Momentum SMA {P} 10-day by year: " + ", ".join(f"{y} {r['mean'] * 100:+.2f}% ({int(r['count'])})" for y, r in sorted(by.iterrows(), reverse=True)), flush=True)
