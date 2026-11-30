"""Super SIP: put each fortnightly super contribution into the strongest Member Direct asset (30 Nov 2026, Amritpal: "This is for investment
as super contribution gets added fortnightly like a SIP, I want to SIP in assets as per our app strength ratings like ETFs closing ATH and
trading above etc.").
Universe: data/universe/member_direct.csv (AustralianSuper Member Direct list he sent: ~93 ETFs, 5 LICs, ~295 shares). Yahoo .AX,
dividend-adjusted closes (total return). Today's list = survivorship (dead / delisted products are missing).
Every 10 trading days (fortnight) A$1,000 arrives; A$10 brokerage a trade + 0.1% spread; all of it buys ONE asset (one brokerage):
  BENCH X  always the same ETF (VGS, IVV, NDQ, DHHF, A200, VAS)
  UP       strongest 6-month return among assets whose last weekly close is above a RISING 30-week SMA (else VGS)
  ATH      strongest 6-month return among assets whose last completed MONTH closed at an all-time high (>= 12 months of history) and
           above a rising 30-week SMA (else VGS)
  NEAR     strongest 6-month return among assets within 5% of their all-time high and above a rising 30-week SMA (else VGS)
  ...+X    same buys, plus an exit: on a contribution day sell any holding whose last weekly close is below its 30-week SMA; the cash goes
           into that day's pick
Universes: ETF (ETFs + LICs), ALL (ETFs + LICs + shares). Signals from the previous close, bought at that day's close.
Reported (SIP started at each date, valued to now): time-weighted return a year (unit price), worst fall of the unit price,
money-weighted return (XIRR), final value / contributed, trades. Also today's top picks per rule. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__))
U = pd.read_csv(os.path.join(HERE, "..", "..", "data", "universe", "member_direct.csv"))
AMT, BROK, SPREAD, STEP = 1000.0, 10.0, 0.001, 10
BENCH = ("VGS", "IVV", "NDQ", "DHHF", "A200", "VAS")


def load(codes):
    out = {}
    for i in range(0, len(codes), 100):
        ch = [c + ".AX" for c in codes[i:i + 100]]
        d = yf.download(ch, start="2010-01-01", auto_adjust=True, progress=False, group_by="column", threads=True)["Close"]
        if isinstance(d, pd.Series):
            d = d.to_frame(ch[0])
        for t in d.columns:
            s = d[t].dropna(); s = s[s > 0]
            if len(s) < 300:
                continue
            r = np.log(s).diff().abs()
            bad = r[r > 0.35]                                   # split / data glitch: keep only the data after the last one
            if len(bad):
                s = s[s.index > bad.index[-1]]
            if len(s) >= 300:
                out[t.replace(".AX", "")] = s
    return pd.DataFrame(out).sort_index()


def features(P):
    D = P.index
    W = P.resample("W-FRI").last(); S30 = W.rolling(30, min_periods=30).mean()
    up_w = (W > S30) & (S30 > S30.shift(4)); below_w = W < S30
    M = P.resample("ME").last(); athm = (M >= M.cummax()) & (M.notna().cumsum() >= 12)
    # shift so that a day only sees COMPLETED weeks / months
    wi = W.index.searchsorted(D, side="left") - 1; mi = M.index.searchsorted(D, side="left") - 1
    UP = pd.DataFrame(np.where(wi[:, None] >= 0, up_w.to_numpy()[np.maximum(wi, 0)], False), index=D, columns=P.columns)
    BEL = pd.DataFrame(np.where(wi[:, None] >= 0, below_w.to_numpy()[np.maximum(wi, 0)], False), index=D, columns=P.columns)
    ATH = pd.DataFrame(np.where(mi[:, None] >= 0, athm.to_numpy()[np.maximum(mi, 0)], False), index=D, columns=P.columns)
    R6 = P / P.shift(126) - 1
    NEAR = P >= 0.95 * P.cummax()
    return dict(UP=UP, BEL=BEL, ATH=ATH & UP, NEAR=NEAR & UP, R6=R6)


def xirr(cfs):
    t = np.array([(d - cfs[0][0]).days / 365.25 for d, _ in cfs]); v = np.array([x for _, x in cfs])
    lo, hi = -0.99, 5.0
    f = lambda r: (v / (1 + r) ** t).sum()
    if f(lo) * f(hi) > 0:
        return np.nan
    for _ in range(200):
        mid = (lo + hi) / 2
        if f(lo) * f(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return mid


def run(P, F, rule, univ, start, exit_rule):
    D = P.index; days = np.where(D >= start)[0]
    if not len(days):
        return None
    cols = list(P.columns); ci = {c: k for k, c in enumerate(cols)}; px = P.to_numpy()
    held = {}; cash = 0.0; units = 0.0; nav = []; cfs = []; trades = 0
    contrib = set(days[::STEP]); picks = []
    for d in days:
        prices = px[d]
        val = cash + sum(q * prices[ci[a]] for a, q in held.items() if not np.isnan(prices[ci[a]]))
        unit = val / units if units > 0 else 1.0
        if d in contrib and d > 0:
            y = d - 1
            if exit_rule:
                for a in list(held):
                    if F["BEL"].iat[y, ci[a]] and not np.isnan(prices[ci[a]]):
                        cash += held.pop(a) * prices[ci[a]] * (1 - SPREAD) - BROK; trades += 1
            if rule.startswith("BENCH"):
                pick = rule.split()[1]
            else:
                ok = F[rule].iloc[y] & univ & P.iloc[d].notna() & F["R6"].iloc[y].notna()
                cand = F["R6"].iloc[y][ok]
                pick = cand.idxmax() if len(cand) else "VGS"
            if pick not in ci or np.isnan(prices[ci[pick]]):
                pick = "VGS"
            units += AMT / unit; cash += AMT; cfs.append((D[d], -AMT))
            buy = cash - BROK
            if buy > 0:
                held[pick] = held.get(pick, 0.0) + buy * (1 - SPREAD) / prices[ci[pick]]; cash = 0.0; trades += 1
            picks.append(pick)
            val = cash + sum(q * prices[ci[a]] for a, q in held.items() if not np.isnan(prices[ci[a]]))
        nav.append(val / units if units > 0 else 1.0)
    nav = np.array(nav); yrs = (D[days[-1]] - D[days[0]]).days / 365.25
    final = cash + sum(q * px[days[-1]][ci[a]] for a, q in held.items() if not np.isnan(px[days[-1]][ci[a]]))
    cfs.append((D[days[-1]], final))
    paid = -sum(x for _, x in cfs[:-1])
    top = pd.Series(picks).value_counts().head(4)
    return dict(twr=(nav[-1] / nav[0]) ** (1 / yrs) - 1 if yrs > 0.3 else np.nan, dd=(nav / np.maximum.accumulate(nav) - 1).min(),
                irr=xirr(cfs), mult=final / paid, trades=trades, top=", ".join(f"{k} {v}" for k, v in top.items()))


def main():
    pilot = bool(os.environ.get("PILOT"))
    codes = list(U[U.type.isin(["etf", "lic"])].code) + ([] if pilot else list(U[U.type == "share"].code))
    P = load(codes); P = P.ffill(limit=5)
    typ = dict(zip(U.code, U.type))
    print(f"R| loaded {P.shape[1]} of {len(codes)} codes ({sum(typ.get(c) != 'share' for c in P.columns)} ETFs/LICs), "
          f"{P.index[0]:%Y-%m-%d} -> {P.index[-1]:%Y-%m-%d}", flush=True)
    first = P.apply(lambda s: s.first_valid_index())
    print("R| ETF history starts: " + " ".join(f"{c}:{first[c]:%Y}" for c in sorted(P.columns, key=lambda c: first[c]) if typ.get(c) != "share"), flush=True)
    F = features(P)
    UE = pd.Series([typ.get(c) != "share" for c in P.columns], index=P.columns); UA = pd.Series(True, index=P.columns)
    rules = [f"BENCH {b}" for b in BENCH if b in P.columns]
    for st in ("2014-01-01", "2018-01-01", "2021-01-01", "2023-01-01"):
        print(f"R| ===== SIP started {st[:4]} (A${AMT:,.0f} a fortnight, A${BROK:.0f} brokerage, valued {P.index[-1]:%d %b %Y})", flush=True)
        jobs = [(r, "-", UE, False) for r in rules]
        for uname, uv in (("ETF", UE),) + ((("ALL", UA),) if not pilot else ()):
            for r in ("UP", "ATH", "NEAR"):
                jobs += [(r, uname, uv, False), (r, uname, uv, True)]
        for r, uname, uv, ex in jobs:
            o = run(P, F, r, uv, pd.Timestamp(st), ex)
            if o is None:
                continue
            nm = f"{r}{'+X' if ex else ''} {uname}" if not r.startswith("BENCH") else r
            print(f"R|   {nm:14} | TWR {o['twr'] * 100:+6.1f}%/yr  fall {o['dd'] * 100:6.1f}%  XIRR {o['irr'] * 100:+6.1f}%  value x{o['mult']:.2f}  "
                  f"trades {o['trades']:4} | most bought: {o['top']}", flush=True)
    y = len(P) - 1
    for r in ("UP", "ATH", "NEAR"):
        for uname, uv in (("ETF", UE),) + ((("ALL", UA),) if not pilot else ()):
            ok = F[r].iloc[y] & uv & F["R6"].iloc[y].notna()
            c = F["R6"].iloc[y][ok].sort_values(ascending=False).head(8)
            print(f"R| today {r:4} {uname}: " + (", ".join(f"{k} {v * 100:+.0f}%" for k, v in c.items()) or "none (would buy VGS)"), flush=True)


if __name__ == "__main__":
    main()
