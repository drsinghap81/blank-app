"""Iron fly on Nifty expiry day centred on the running VWAP (12 Dec 2026, Amritpal: "So if we do an iron fly on expiry day near that
vwap price", after nifty_expiry_vwap.py found the expiry close sits ~0.17% from that day's own full-day VWAP).
The full-day VWAP is only known at the close, so the test uses the RUNNING VWAP at the entry time (NIFTYBEES-volume-weighted Nifty
typical price from 09:15), against a control fly centred on the spot price at the same time.
  entry times: end of the 10:15 / 11:15 / 12:15 / 13:15 / 14:15 hourly bar (60-minute data, Nov 2023 -> Nov 2026), and 5-minute
  data Aug -> Nov 2026 as a check; centre strike = nearest 50; wings +-100 / 150 / 200; held to the expiry close (settles at intrinsic).
Key number (no option prices needed): how far the expiry close ends from the centre strike, VWAP-centred vs spot-centred.
P&L estimate: credit priced with Black-Scholes from the previous day's ATM implied volatility of the expiring options (bhavcopy),
time left = trading hours to 15:30 / (252 x 6.25 h); costs 4 legs x (0.5 pt + 0.3%) + ~2 pts fees. An approximation (real expiry-day
premiums and skew differ) - the distance comparison is the reliable part.
Run locally: python nifty_expiry_vwap_fly.py <hourly dir> <opt dir>"""
import glob, math, os, sys
import numpy as np, pandas as pd

H, OD = sys.argv[1], sys.argv[2]
O = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in sorted(glob.glob(os.path.join(OD, "opt_*.csv.gz")))[-3:]])
O = O[(O.SYMBOL == "NIFTY")]
exps = sorted(O[O.INST == "OPT"].EXPIRY.unique())
N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))  # noqa: E731


def bs(S, K, T, v, cp):
    if T <= 0 or v <= 0:
        return max(S - K, 0) if cp == "C" else max(K - S, 0)
    d1 = (math.log(S / K) + 0.5 * v * v * T) / (v * math.sqrt(T)); d2 = d1 - v * math.sqrt(T)
    return S * N(d1) - K * N(d2) if cp == "C" else K * N(-d2) - S * N(-d1)


def iv_prev(e, d1):
    """ATM implied vol from the previous day's close of the expiring weekly options (straddle approximation)"""
    o = O[(O.Date == d1) & (O.EXPIRY == e) & (O.INST == "OPT")]; f = O[(O.Date == d1) & (O.INST == "FUT")]
    if o.empty or f.empty:
        return None
    S = f.sort_values("EXPIRY").CLOSE.iloc[0]; k = o.STRIKE.iloc[(o.STRIKE - S).abs().argsort().iloc[0]]
    ce = o[(o.STRIKE == k) & (o.TYPE == "CE")]; pe = o[(o.STRIKE == k) & (o.TYPE == "PE")]
    if ce.empty or pe.empty:
        return None
    st = ce.CLOSE.iloc[0] + pe.CLOSE.iloc[0]; T = (6.25 + 6.25) / (252 * 6.25)      # ~ 1 trading day + the expiry day
    return st / (0.8 * S * math.sqrt(T))


def bars(tf):
    a = pd.read_csv(os.path.join(H, f"nifty_{tf}.csv"), parse_dates=["Datetime"]); b = pd.read_csv(os.path.join(H, f"niftybees_{tf}.csv"), parse_dates=["Datetime"])
    m = a.merge(b[["Datetime", "Volume"]].rename(columns={"Volume": "V"}), on="Datetime")
    m["t"] = m.Datetime.dt.tz_localize(None); m["d"] = m.t.dt.normalize(); m["tp"] = (m.High + m.Low + m.Close) / 3
    return m


for tf, times in (("60m", ["10:15", "11:15", "12:15", "13:15", "14:15"]), ("5m", ["10:15", "11:15", "12:15", "13:15", "14:15"])):
    m = bars(tf); bar = pd.Timedelta(minutes=60 if tf == "60m" else 5); days = sorted(m.d.unique()); rows = []
    for e in [x for x in exps if x in set(m.d)]:
        g = m[m.d == e].sort_values("t"); C = g.Close.iloc[-1]; prev = [d for d in days if d < e]
        if not prev:
            continue
        iv = iv_prev(e, prev[-1])
        for T in times:
            hh, mm = map(int, T.split(":")); cut = e + pd.Timedelta(hours=hh, minutes=mm)
            done = g[g.t + bar <= cut]
            if done.empty:
                continue
            V = done.V.sum(); vw = (done.tp * done.V).sum() / V if V > 0 else done.tp.mean(); S = done.Close.iloc[-1]
            left = max((15.5 - (hh + mm / 60)), 0.1) / (252 * 6.25)
            for lab, ctr in (("VWAP", vw), ("spot", S)):
                K = round(ctr / 50) * 50
                for W in (100, 150, 200):
                    pay = min(abs(C - K), W)
                    cr = None
                    if iv:
                        cr = (bs(S, K, left, iv, "C") + bs(S, K, left, iv, "P") - bs(S, K + W, left, iv, "C") - bs(S, K - W, left, iv, "P"))
                        cr -= 4 * 0.5 + 0.003 * (bs(S, K, left, iv, "C") + bs(S, K, left, iv, "P")) * 2 + 2
                    rows.append(dict(e=e, T=T, c=lab, W=W, dist=abs(C - K), pnl=None if cr is None else cr - pay, cr=cr, away=abs(S - vw)))
    R = pd.DataFrame(rows)
    print(f"R| ===== {tf} bars: {R.e.nunique()} expiries {R.e.min().date()} -> {R.e.max().date()}")
    for T in times:
        x = R[(R["T"] == T) & (R.W == 150)]
        a, b = x[x.c == "VWAP"], x[x.c == "spot"]
        print(f"R| entry {T} | close-to-centre gap: VWAP-centred median {a.dist.median():.0f} pts (within 50: {(a.dist <= 50).mean() * 100:.0f}%) | "
              f"spot-centred median {b.dist.median():.0f} pts (within 50: {(b.dist <= 50).mean() * 100:.0f}%) | spot vs VWAP at entry {a.away.median():.0f} pts")
        for W in (100, 150, 200):
            for lab in ("VWAP", "spot"):
                y = R[(R["T"] == T) & (R.W == W) & (R.c == lab)].dropna(subset=["pnl"])
                if len(y):
                    print(f"R|      wings {W} {lab:4s}: est. credit {y.cr.median():5.1f} pts | avg {y.pnl.mean():+6.1f} pts (Rs {y.pnl.mean() * 65:+,.0f} a lot) | won {(y.pnl > 0).mean() * 100:3.0f}% | worst {y.pnl.min():+.0f}")
