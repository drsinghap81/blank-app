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
TERM DEPOSIT (30 Nov, "consider term deposit returns also and my tax obligations too"): a synthetic TD = RBA cash rate + a premium
(today's 180-day Member Direct rate 5.35% anchors it), interest taxed 15%, no brokerage, treated as liquid. Used as a benchmark (all in
TD) and as the fallback when no asset passes the rule ("else TD"); exits (+X) go to that day's pick (TD if nothing passes).
TAX (super fund, accumulation phase): realised gains taxed 15% if held < 12 months, 10% if held longer, losses carried forward; value is
also shown after selling everything at the end (10% on unrealised gains). Dividend tax / franking credits are NOT modelled (adjusted
prices reinvest dividends untaxed) - similar for every rule; contributions tax (15%) is the same for every rule and left out.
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


def td_series(D):
    """synthetic term-deposit 'price': RBA cash rate target + a premium (today's Member Direct 180-day TD 5.35% anchors it), interest
    taxed 15% as earned, no brokerage, treated as liquid (real TDs lock for 90-365 days)."""
    rate = None
    try:
        import io
        import urllib.request
        raw = urllib.request.urlopen("https://www.rba.gov.au/statistics/tables/csv/f1.1-data.csv", timeout=30).read().decode("latin-1")
        lines = raw.splitlines(); hdr = next(i for i, x in enumerate(lines) if x.startswith("Series ID"))
        df = pd.read_csv(io.StringIO("\n".join([lines[hdr]] + lines[hdr + 1:])))
        col = "FIRMMCRTD" if "FIRMMCRTD" in df.columns else df.columns[1]
        df["d"] = pd.to_datetime(df.iloc[:, 0], dayfirst=True, errors="coerce")
        r = pd.to_numeric(df[col], errors="coerce"); rate = pd.Series(r.values, index=df.d).dropna().sort_index()
        rate = rate[~rate.index.duplicated()]
        print(f"R| RBA cash rate loaded: {rate.index[0]:%Y-%m} -> {rate.index[-1]:%Y-%m}, latest {rate.iloc[-1]:.2f}%", flush=True)
    except Exception as ex:  # noqa: BLE001
        print(f"R| RBA cash rate not reachable ({str(ex)[:60]}) - using a yearly table", flush=True)
        tbl = {2010: 4.5, 2011: 4.5, 2012: 3.5, 2013: 2.75, 2014: 2.5, 2015: 2.1, 2016: 1.6, 2017: 1.5, 2018: 1.5, 2019: 1.1, 2020: 0.4,
               2021: 0.1, 2022: 1.3, 2023: 3.9, 2024: 4.35, 2025: 3.9, 2026: 3.6}
        rate = pd.Series({pd.Timestamp(f"{y}-01-01"): v for y, v in tbl.items()})
    prem = min(1.5, max(0.25, 5.35 - float(rate.iloc[-1])))
    r = rate.reindex(D, method="ffill").fillna(rate.iloc[0]).to_numpy() + prem
    daily = (r / 100 * 0.85) / 365.25 * np.r_[0, np.diff(D.values).astype("timedelta64[D]").astype(float)]
    print(f"R| term deposit = cash rate + {prem:.2f}% (after 15% tax on interest); average {np.mean(r):.2f}% a year before tax", flush=True)
    return pd.Series(np.cumprod(1 + daily), index=D)


def run(P, F, rule, univ, start, exit_rule, fb="VGS"):
    """lots carry cost and date: a sale pays 15% tax on gains held < 12 months, 10% if held longer (super fund rates); losses carry forward."""
    D = P.index; days = np.where(D >= start)[0]
    if not len(days):
        return None
    cols = list(P.columns); ci = {c: k for k, c in enumerate(cols)}; px = P.to_numpy()
    held = {}; cash = 0.0; units = 0.0; nav = []; cfs = []; trades = 0; taxpaid = 0.0; loss = 0.0
    contrib = set(days[::STEP]); picks = []

    def value(prices):
        return cash + sum(q * prices[ci[a]] for a, L in held.items() for q, _, _ in L if not np.isnan(prices[ci[a]]))

    def fee(a):
        return 0.0 if a == "TD" else BROK

    for d in days:
        prices = px[d]
        val = value(prices)
        unit = val / units if units > 0 and val > 0 else 1.0
        if d in contrib and d > 0:
            y = d - 1
            if exit_rule:
                for a in list(held):
                    if a != "TD" and F["BEL"].iat[y, ci[a]] and not np.isnan(prices[ci[a]]):
                        sp = prices[ci[a]] * (1 - SPREAD); proceeds = 0.0; tax = 0.0
                        for q, cost, bd in held.pop(a):
                            g = q * (sp - cost); proceeds += q * sp
                            if g > 0:
                                use = min(loss, g); g -= use; loss -= use
                                tax += g * (0.10 if (D[d] - bd).days >= 365 else 0.15)
                            else:
                                loss += -g
                        cash += proceeds - tax - BROK; taxpaid += tax; trades += 1
            if rule.startswith("BENCH"):
                pick = rule.split()[1]
            else:
                ok = F[rule].iloc[y] & univ & P.iloc[d].notna() & F["R6"].iloc[y].notna()
                cand = F["R6"].iloc[y][ok].drop("TD", errors="ignore")
                pick = cand.idxmax() if len(cand) else fb
            for alt in (pick, fb, "VGS", "IOO", "VTS", "STW"):
                if alt in ci and not np.isnan(prices[ci[alt]]):
                    pick = alt; break
            units += AMT / unit; cash += AMT; cfs.append((D[d], -AMT))
            buy = cash - fee(pick)
            if buy > 0:
                p0 = prices[ci[pick]] * (1 + (0 if pick == "TD" else SPREAD))
                held.setdefault(pick, []).append((buy / p0, p0, D[d])); cash = 0.0; trades += 1
            picks.append(pick)
            val = value(prices)
        nav.append(val / units if units > 0 else 1.0)
    nav = np.array(nav); yrs = (D[days[-1]] - D[days[0]]).days / 365.25
    last = px[days[-1]]; final = value(last)
    unreal = sum(q * (last[ci[a]] - c) for a, L in held.items() for q, c, _ in L if a != "TD" and not np.isnan(last[ci[a]]))
    cfs.append((D[days[-1]], final))
    paid = -sum(x for _, x in cfs[:-1])
    top = pd.Series(picks).value_counts().head(4)
    return dict(twr=(nav[-1] / nav[0]) ** (1 / yrs) - 1 if yrs > 0.3 else np.nan, dd=(nav / np.maximum.accumulate(nav) - 1).min(),
                irr=xirr(cfs), mult=final / paid, mult_x=(final - 0.10 * max(0, unreal - loss)) / paid, tax=taxpaid / paid,
                trades=trades, top=", ".join(f"{k} {v}" for k, v in top.items()))


def main():
    pilot = bool(os.environ.get("PILOT"))
    codes = list(U[U.type.isin(["etf", "lic"])].code) + ([] if pilot else list(U[U.type == "share"].code))
    P = load(codes); P = P.ffill(limit=5); P["TD"] = td_series(P.index)
    typ = dict(zip(U.code, U.type)); typ["TD"] = "td"
    print(f"R| loaded {P.shape[1]} of {len(codes)} codes ({sum(typ.get(c) != 'share' for c in P.columns)} ETFs/LICs), "
          f"{P.index[0]:%Y-%m-%d} -> {P.index[-1]:%Y-%m-%d}", flush=True)
    first = P.apply(lambda s: s.first_valid_index())
    print("R| ETF history starts: " + " ".join(f"{c}:{first[c]:%Y}" for c in sorted(P.columns, key=lambda c: first[c]) if typ.get(c) != "share"), flush=True)
    F = features(P)
    UE = pd.Series([typ.get(c) not in ("share", "td") for c in P.columns], index=P.columns); UA = pd.Series([c != "TD" for c in P.columns], index=P.columns)
    rules = [f"BENCH {b}" for b in BENCH + ("TD",) if b in P.columns]
    for st in ("2016-01-01", "2018-01-01", "2021-01-01", "2023-01-01"):
        print(f"R| ===== SIP started {st[:4]} (A${AMT:,.0f} a fortnight, A${BROK:.0f} brokerage, valued {P.index[-1]:%d %b %Y})", flush=True)
        jobs = [(r, "-", UE, False, "VGS") for r in rules]
        for uname, uv in (("ETF", UE),) + ((("ALL", UA),) if not pilot else ()):
            for r in ("UP", "ATH", "NEAR"):
                jobs += [(r, uname, uv, False, "VGS"), (r, uname, uv, False, "TD"), (r, uname, uv, True, "TD")]
        for r, uname, uv, ex, fb in jobs:
            o = run(P, F, r, uv, pd.Timestamp(st), ex, fb)
            if o is None:
                continue
            nm = f"{r}{'+X' if ex else ''} {uname} else {fb}" if not r.startswith("BENCH") else r
            print(f"R|   {nm:20} | TWR {o['twr'] * 100:+6.1f}%/yr  fall {o['dd'] * 100:6.1f}%  XIRR {o['irr'] * 100:+6.1f}%  value x{o['mult']:.2f} "
                  f"(x{o['mult_x']:.2f} if all sold, 10% CGT)  tax paid {o['tax'] * 100:.1f}% of contributions  trades {o['trades']:4} | most bought: {o['top']}", flush=True)
    y = len(P) - 1
    for r in ("UP", "ATH", "NEAR"):
        for uname, uv in (("ETF", UE),) + ((("ALL", UA),) if not pilot else ()):
            ok = F[r].iloc[y] & uv & F["R6"].iloc[y].notna()
            c = F["R6"].iloc[y][ok].sort_values(ascending=False).head(8)
            print(f"R| today {r:4} {uname}: " + (", ".join(f"{k} {v * 100:+.0f}%" for k, v in c.items()) or "none (would buy VGS)"), flush=True)


if __name__ == "__main__":
    main()
