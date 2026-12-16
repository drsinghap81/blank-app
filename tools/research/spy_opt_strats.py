"""16 Dec 2026 (Amritpal: "Also can you test other option strategies too on SPY"). The option books that held up on Nifty, on SPY,
daily closes 2005 -> Dec 2026. No free SPY option price history exists, so options are PRICED: Black-Scholes on SPY with
IV = VIX/100 x 0.95 at the money and a skew (IV x (1 - 2 x ln(K/F)), clipped 0.6-1.8 x ATM: out-of-the-money puts dearer,
calls cheaper - roughly SPX's usual smile). Treat results as a model, not fills; compared with Cboe's published PUT index.
Monthly expiry = 3rd Friday. 1 set = 1 contract a leg (100 shares). Costs: $0.03 a contract a side slippage + $0.65 a contract a side.
Books (entry = first close 42-48 days before the monthly expiry, unless said):
  STRADDLE45  sell ATM call + put; take 50%, stop at a loss of 1x credit, out at 21 days
  STRANGLE45  sell call / put one ATM-straddle-price either side; same exits
  CONDOR45    sell 16-delta call + put, buy wings $10 further; take 50%, stop at loss 2x credit, out at 21 days
  PCS45       sell 30-delta put, buy 16-delta put; take 50%, out at 21 days, no stop
  CSP45       sell 30-delta put (cash-secured); take 50%, out at 21 days
  BATMAN      18-21 days before expiry: each side buy 1 option 0.5% ITM, sell 2 at 4% OTM, buy 1 at 7% OTM; hold to expiry;
              BATMAN_SHIFT rebuilds a side once if its value change strays from delta x move by 25% of its premium."""
import math, os
import numpy as np, pandas as pd
import yfinance as yf

SL, FEE = 0.03, 0.65


def load():
    s = yf.download("SPY", start="2004-06-01", auto_adjust=False, progress=False)
    v = yf.download("^VIX", start="2004-06-01", auto_adjust=False, progress=False)
    for d in (s, v):
        if isinstance(d.columns, pd.MultiIndex):
            d.columns = d.columns.get_level_values(0)
    d = pd.DataFrame(dict(S=s["Close"], V=v["Close"])).dropna()
    return d[d.index >= "2005-01-01"]


def N(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def iv(F, K, vix):
    a = vix / 100 * 0.95
    return a * min(1.8, max(0.6, 1 - 2 * math.log(K / F)))


def bs(F, K, T, vix, cp):
    if T <= 1e-6:
        return max(0.0, F - K) if cp == "C" else max(0.0, K - F)
    v = iv(F, K, vix); s = v * math.sqrt(T); d1 = (math.log(F / K) + 0.5 * s * s) / s; d2 = d1 - s
    return F * N(d1) - K * N(d2) if cp == "C" else K * N(-d2) - F * N(-d1)


def delta(F, K, T, vix, cp):
    if T <= 1e-6:
        return (1.0 if F > K else 0.0) if cp == "C" else (-1.0 if F < K else 0.0)
    v = iv(F, K, vix); s = v * math.sqrt(T); d1 = (math.log(F / K) + 0.5 * s * s) / s
    return N(d1) if cp == "C" else N(d1) - 1


def k_delta(F, T, vix, cp, target):
    ks = np.arange(round(F * 0.6), round(F * 1.4) + 1, 1.0)
    return float(min(ks, key=lambda k: abs(abs(delta(F, k, T, vix, cp)) - target)))


def expiries(idx):
    out = []
    for p in pd.period_range(idx[0], idx[-1] + pd.Timedelta(days=60), freq="M"):
        f = [x for x in pd.date_range(p.start_time, p.end_time) if x.weekday() == 4][2]
        prior = idx[idx <= f]
        out.append(prior[-1] if len(prior) and (f - prior[-1]).days <= 3 and f <= idx[-1] else f)
    return out


def val(legs, F, T, vix):
    return sum(q * bs(F, k, T, vix, cp) for q, k, cp in legs)


def cost(legs, px):
    return sum(abs(q) * (SL + FEE / 100) for q, k, cp in legs if px is None or True)


def run(d, name):
    idx = d.index; E = expiries(idx); res = []
    for e in E:
        if e > idx[-1]:
            break
        win = (18, 21) if name.startswith("BATMAN") else (42, 48)
        cand = [t for t in idx if win[0] <= (e - t).days <= win[1]]
        if not cand:
            continue
        t0 = cand[0]; F0, V0 = d.S[t0], d.V[t0]; T0 = (e - t0).days / 365
        a = round(F0)
        if name == "STRADDLE45":
            legs = [(-1, a, "C"), (-1, a, "P")]
        elif name == "STRANGLE45":
            st = bs(F0, a, T0, V0, "C") + bs(F0, a, T0, V0, "P"); legs = [(-1, round(F0 + st), "C"), (-1, round(F0 - st), "P")]
        elif name == "CONDOR45":
            kc, kp = k_delta(F0, T0, V0, "C", 0.16), k_delta(F0, T0, V0, "P", 0.16); legs = [(-1, kc, "C"), (1, kc + 10, "C"), (-1, kp, "P"), (1, kp - 10, "P")]
        elif name == "PCS45":
            legs = [(-1, k_delta(F0, T0, V0, "P", 0.30), "P"), (1, k_delta(F0, T0, V0, "P", 0.16), "P")]
        elif name == "CSP45":
            legs = [(-1, k_delta(F0, T0, V0, "P", 0.30), "P")]
        else:
            def side(F, cp):
                g = 1 if cp == "C" else -1
                return [(1, round(F * (1 - g * 0.005)), cp), (-2, round(F * (1 + g * 0.04)), cp), (1, round(F * (1 + g * 0.07)), cp)]
            legs = side(F0, "C") + side(F0, "P")
        v0 = val(legs, F0, T0, V0); credit = -v0; c = cost(legs, None); pnl_real = 0.0; shifted = False
        sides = None
        if name == "BATMAN_SHIFT":
            sides = {cp: dict(legs=[x for x in legs if x[2] == cp], f0=F0, T0=T0) for cp in "CP"}
            for cp, S_ in sides.items():
                S_["v0"] = val(S_["legs"], F0, T0, V0); S_["d0"] = sum(q * delta(F0, k, T0, V0, cp2) for q, k, cp2 in S_["legs"])
                S_["g"] = sum(abs(q) * bs(F0, k, T0, V0, cp2) for q, k, cp2 in S_["legs"])
        out = None
        for t in [x for x in idx if t0 < x <= e]:
            F, V = d.S[t], d.V[t]; T = max((e - t).days, 0) / 365; left = (e - t).days
            if sides is not None and not shifted and left >= 1:
                for cp, S_ in sides.items():
                    vnow = val(S_["legs"], F, T, V)
                    if abs((vnow - S_["v0"]) - S_["d0"] * (F - S_["f0"])) >= 0.25 * S_["g"]:
                        pnl_real += vnow - S_["v0"]; c += cost(S_["legs"], None)
                        g = 1 if cp == "C" else -1
                        S_["legs"] = [(1, round(F * (1 - g * 0.005)), cp), (-2, round(F * (1 + g * 0.04)), cp), (1, round(F * (1 + g * 0.07)), cp)]
                        S_["v0"] = val(S_["legs"], F, T, V); S_["f0"] = F; c += cost(S_["legs"], None); shifted = True; break
                legs = sides["C"]["legs"] + sides["P"]["legs"]
            vn = val(legs, F, T, V)
            if sides is not None:
                pnl = pnl_real + sum(val(S_["legs"], F, T, V) - S_["v0"] for S_ in sides.values())
            else:
                pnl = vn - v0
            if name.startswith("BATMAN"):
                if t == e:
                    out = pnl; c += cost(legs, None); break       # SPY options settle into shares: close them on the day
                continue
            stop = {"STRADDLE45": -1.0 * credit, "STRANGLE45": -1.0 * credit, "CONDOR45": -2.0 * credit}.get(name)
            if pnl >= 0.5 * credit or (stop is not None and pnl <= stop) or left <= 21 or t == e:
                out = pnl; c += cost(legs, None); break
        if out is None:
            continue
        res.append(dict(t=t0, pnl=(out - c) * 100, credit=credit * 100))
    return pd.DataFrame(res)


d = load()
print(f"R| data {d.index[0].date()} -> {d.index[-1].date()}, SPY {d.S.iloc[-1]:.0f}, VIX {d.V.iloc[-1]:.1f}", flush=True)
for nm in ("STRADDLE45", "STRANGLE45", "CONDOR45", "PCS45", "CSP45", "BATMAN", "BATMAN_SHIFT"):
    z = run(d, nm)
    if z.empty:
        print(f"R| {nm}: none"); continue
    z["y"] = z.t.dt.year; yr = z.groupby("y").pnl.sum(); cum = z.pnl.cumsum(); dd = (cum - cum.cummax()).min()
    a, b = z[z.t < "2023-01-01"], z[z.t >= "2023-01-01"]
    ya = (a.t.max() - a.t.min()).days / 365.25 or 1; yb = max(1, (b.t.max() - b.t.min()).days / 365.25)
    print(f"R| {nm:12s} n {len(z):3d} | ${z.pnl.sum() / ((z.t.max() - z.t.min()).days / 365.25):+7.0f}/yr | 2005-22 ${a.pnl.sum() / ya:+6.0f}/yr | 2023+ ${b.pnl.sum() / yb:+6.0f}/yr "
          f"| won {(z.pnl > 0).mean() * 100:3.0f}% | worst ${z.pnl.min():+7.0f} | DD ${dd:+8.0f} | yrs up {(yr > 0).sum()}/{len(yr)} | "
          f"2008 ${yr.get(2008, 0):+.0f} 2020 ${yr.get(2020, 0):+.0f} 2022 ${yr.get(2022, 0):+.0f} 2024 ${yr.get(2024, 0):+.0f} 2025 ${yr.get(2025, 0):+.0f} 2026 ${yr.get(2026, 0):+.0f}", flush=True)
