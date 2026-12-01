"""Equity / debt / gold in equal thirds outside Super (2 Dec 2026, Amritpal: "test a mix of equal proportion for equity debt and gold"
-> "Yes add, also test for baskets other than super"). Super version: claude/super-equity-debt-gold-thirds-test.md.

India (rupees): equity NIFTYBEES (Nifty 50 ETF) or Nifty 50 + MON100 (Nasdaq 100 in rupees); debt = mutual fund NAVs from AMFI via
mfapi.in (direct growth plans): a liquid fund (cash), a short-term debt fund, a gilt fund; gold GOLDBEES. Yahoo adjusted closes.
US (US$): SPY / IEF (7-10y Treasuries) or BIL (T-bills) / GLD, and VT (world shares).
Rules: quarterly rebalance back to target, 0.1% cost on each rebalance trade; no tax (India: gains taxed at exit only - not modelled).
Two measures: time-weighted return a year + worst fall (lump sum), and a monthly SIP (same amount each month into the most underweight
holding) -> XIRR and value / paid. Windows: from 2023, 2021, 2018, 2016 (India liquid / gilt direct plans start 2013), US also 2010.
Comparators: 100% equity, 60/40 equity/debt, India's app ETF-rotation instruments held fixed. Prints R| lines."""
import json
import urllib.parse
import urllib.request

import numpy as np
import pandas as pd
import yfinance as yf

COST = 0.001
ALL = None


def mf(q, must=("direct", "growth"), avoid=("idcw", "dividend", "bonus", "regular", "segregated", " pf ", "institutional")):
    """NAV history of the mfapi.in scheme matching q (direct growth) that is still reporting and has the longest history."""
    global ALL
    if ALL is None:                                       # the full AMFI scheme list (search returns 15 at most)
        ALL = json.load(urllib.request.urlopen("https://api.mfapi.in/mf", timeout=120))
    words = q.lower().split()
    def ok(x):
        nm = " " + x["schemeName"].lower().replace("-", " ") + " "
        return all(w in nm for w in words) and all(w in nm for w in must) and not any(w in nm for w in avoid)
    r = [x for x in ALL if ok(x)][:8]
    best = None
    for s in r:
        nm = " " + s["schemeName"].lower().replace("-", " ") + " "
        if not all(w in nm for w in must) or any(w in nm for w in avoid):
            continue
        d = json.load(urllib.request.urlopen(f"https://api.mfapi.in/mf/{s['schemeCode']}", timeout=60))["data"]
        x = pd.Series({pd.to_datetime(v["date"], dayfirst=True): float(v["nav"]) for v in d}).sort_index()
        if x.index[-1] >= pd.Timestamp.now() - pd.Timedelta(days=20) and (best is None or x.index[0] < best[1].index[0]):
            best = (s["schemeName"], x)
    if best:
        print(f"R| {q} -> {best[0]} ({best[1].index[0].date()} -> {best[1].index[-1].date()})", flush=True)
        return best[1]
    print(f"R| {q}: no current direct-growth match in {len(r)} results: " + " | ".join(x["schemeName"] for x in r), flush=True)
    return None


def yh(codes):
    d = yf.download(codes, start="2009-01-01", auto_adjust=True, progress=False, threads=True)["Close"]
    d = d if isinstance(d, pd.DataFrame) else d.to_frame(codes[0])
    for c in d.columns:                                   # Yahoo split / unit glitches: a one-day move over 25% is dropped
        x = d[c].dropna(); r = x.pct_change()
        bad = r.abs() > 0.25
        if bad.any():
            print(f"R| {c}: {int(bad.sum())} glitch days removed ({', '.join(str(i.date()) for i in r.index[bad][:4])})", flush=True)
            r[bad] = 0; d[c] = (x.iloc[0] * (1 + r.fillna(0)).cumprod()).reindex(d.index)
    return d


def run(P, w, start):
    """quarterly rebalanced lump sum (TWR, worst fall) and a monthly SIP into the most underweight holding (XIRR, value / paid)"""
    X = P[list(w)].loc[start:].dropna()
    if len(X) < 60:
        return None
    r = X.pct_change().fillna(0).to_numpy(); W = np.array([w[k] for k in X.columns]); W = W / W.sum()
    hold = W.copy(); nav = [1.0]; q0 = X.index[0].quarter
    sip = np.zeros(len(W)); paid = 0.0; cfs = []; m0 = None
    for i in range(1, len(X)):
        hold = hold * (1 + r[i]); sip = sip * (1 + r[i]); nav.append(hold.sum())
        d = X.index[i]
        if d.quarter != q0:                                    # quarter start: back to target
            q0 = d.quarter; tot = hold.sum(); tgt = W * tot; hold = tgt - np.abs(tgt - hold) * COST
            st = sip.sum()
            if st > 0:
                t2 = W * st; sip = t2 - np.abs(t2 - sip) * COST
        if d.month != m0:                                      # first session of a month: SIP 1 unit
            m0 = d.month; st = sip.sum(); k = int(np.argmax(W * (st + 1) - sip)); sip[k] += 1 - COST; paid += 1; cfs.append((d, -1.0))
    nav = np.array(nav); yrs = (X.index[-1] - X.index[0]).days / 365.25
    cfs.append((X.index[-1], sip.sum()))
    return dict(twr=nav[-1] ** (1 / yrs) - 1, dd=(nav / np.maximum.accumulate(nav) - 1).min(), irr=xirr(cfs), mult=sip.sum() / paid,
                worst_yr=min((g.iloc[-1] / g.iloc[0] - 1) for _, g in pd.Series(nav, index=X.index).groupby(X.index.year) if len(g) > 100))


def xirr(cfs):
    t0 = cfs[0][0]; ts = np.array([(d - t0).days / 365.25 for d, _ in cfs]); v = np.array([x for _, x in cfs])
    lo, hi = -0.9, 1.0
    for _ in range(100):
        m = (lo + hi) / 2
        if (v / (1 + m) ** ts).sum() > 0:
            lo = m
        else:
            hi = m
    return (lo + hi) / 2


def show(P, B, starts, cur):
    for st in starts:
        print(f"R| ===== from {st[:4]} ({cur}), valued {P.index[-1]:%d %b %Y}", flush=True)
        for nm, w in B:
            o = run(P, w, st)
            if o is None:
                print(f"R|   {nm:42} | not enough data", flush=True); continue
            print(f"R|   {nm:42} | {o['twr'] * 100:+6.1f}%/yr worst fall {o['dd'] * 100:6.1f}% worst cal. year {o['worst_yr'] * 100:6.1f}% | "
                  f"SIP XIRR {o['irr'] * 100:+6.1f}% value x{o['mult']:.2f}", flush=True)


def main():
    # ---- India
    Y = yh(["NIFTYBEES.NS", "GOLDBEES.NS", "MON100.NS", "MID150BEES.NS"])
    def first(*qs):
        for q in qs:
            try:
                x = mf(q)
            except Exception as ex:  # noqa: BLE001
                print(f"R| {q}: {ex}", flush=True); x = None
            if x is not None:
                return x
        raise RuntimeError("no fund for " + qs[0])
    D = {"LIQ": first("SBI Liquid", "HDFC Liquid"),
         "STD": first("HDFC Short Term Debt", "ICICI Prudential Short Term Fund", "Kotak Bond Short Term", "Aditya Birla Sun Life Short Term Fund"),
         "GILT": first("ICICI Prudential Gilt Fund", "SBI Magnum Gilt Fund", "HDFC Gilt Fund")}
    P = Y.join(pd.DataFrame(D), how="left").ffill(limit=7)
    P = P[P.index.dayofweek < 5].rename(columns=lambda c: c.replace(".NS", ""))
    NB, GB, MN = "NIFTYBEES", "GOLDBEES", "MON100"
    B = [("Nifty 100%", {NB: 1}),
         ("THIRDS Nifty / liquid fund / gold", {NB: 1, "LIQ": 1, GB: 1}),
         ("THIRDS Nifty / short-term debt / gold", {NB: 1, "STD": 1, GB: 1}),
         ("THIRDS Nifty / gilt fund / gold", {NB: 1, "GILT": 1, GB: 1}),
         ("THIRDS (Nifty+Nasdaq) / short-term debt / gold", {NB: .5, MN: .5, "STD": 1, GB: 1}),
         ("60/40 Nifty / short-term debt", {NB: .6, "STD": .4}),
         ("Nifty 80 / gold 20", {NB: .8, GB: .2}),
         ("Fixed 4: Nifty / Midcap / gold / Nasdaq", {NB: 1, "MID150BEES": 1, GB: 1, MN: 1})]
    show(P, B, ("2023-01-01", "2021-01-01", "2018-01-01", "2016-01-01"), "India, rupees")
    # ---- US
    U = yh(["SPY", "IEF", "BIL", "GLD", "VT", "AGG"])
    U = U[U.index.dayofweek < 5].ffill(limit=5)
    B = [("S&P 500 100%", {"SPY": 1}),
         ("THIRDS SPY / IEF / GLD", {"SPY": 1, "IEF": 1, "GLD": 1}),
         ("THIRDS SPY / BIL (T-bills) / GLD", {"SPY": 1, "BIL": 1, "GLD": 1}),
         ("THIRDS VT (world) / IEF / GLD", {"VT": 1, "IEF": 1, "GLD": 1}),
         ("60/40 SPY / AGG", {"SPY": .6, "AGG": .4}),
         ("SPY 80 / GLD 20", {"SPY": .8, "GLD": .2})]
    show(U, B, ("2023-01-01", "2021-01-01", "2018-01-01", "2016-01-01", "2010-01-01"), "US$")


if __name__ == "__main__":
    main()
