"""Edge Scout 16 Dec 2026, P1: dividend-month premium (Hartzmark & Solomon 2013, "The dividend month premium", JFE).
A stock is a predicted payer in month m if it went ex-dividend in month m-12 (variant: m-12 or m-6). Each month-end buy
equal weight all liquid predicted payers for the next month; total return (auto-adjusted prices include dividends).
Baselines: all liquid stocks that paid any dividend in the last 12 months, non-predicted payers, all liquid stocks, index.
Large-cap version: top 500 US / top 100 ASX by 60-day median value. Costs per side on turnover: US 0.1%, ASX 0.25%.
Universe = today's listed stocks (survivors). Dividend tax ignored. ENV MARKET=US|ASX (default both). Prints R| lines."""
import os
import time

import numpy as np
import pandas as pd
import yfinance as yf

from es_common import PILOT, symbols

CFG = dict(US=dict(cost=0.001, minval=2e7, minpx=5, top=500, bench="SPY"),
           ASX=dict(cost=0.0025, minval=1e6, minpx=1, top=100, bench="^AXJO"))


def load(market):
    u = symbols(market)
    if "board" in u and (u.board == "main").any():
        u = u[u.board == "main"]
    tick = sorted(set(u.ticker))
    if PILOT:
        tick = tick[:300]
    C, V, DV = {}, {}, {}
    for i in range(0, len(tick), 200):
        ch = tick[i:i + 200]; d = None
        for _ in range(3):
            try:
                d = yf.download(ch, start="2008-01-01", auto_adjust=True, actions=True, progress=False, group_by="column", threads=True); break
            except Exception as e:  # noqa: BLE001
                print("retry", e, flush=True); time.sleep(20)
        if d is None or d.empty:
            continue
        for t in ch:
            try:
                C[t] = d["Close"][t]; V[t] = d["Volume"][t]
                DV[t] = d["Dividends"][t] if "Dividends" in d.columns.get_level_values(0) else None
            except Exception:  # noqa: BLE001
                pass
        if i % 1000 == 0:
            print("R| loaded", market, i + len(ch), flush=True)
    C = pd.DataFrame(C); V = pd.DataFrame(V).reindex(C.index)
    DV = pd.DataFrame({k: v for k, v in DV.items() if v is not None}).reindex(C.index).fillna(0)
    for X in (C, V, DV):
        X.index = pd.to_datetime(X.index).tz_localize(None)
    C = C.mask(C <= 0)
    return C, V, DV


def stats(r, lab):
    r = r.dropna()
    if len(r) < 6:
        return f"{lab} n/a"
    eq = (1 + r).cumprod(); yrs = len(r) / 12
    cagr = eq.iloc[-1] ** (1 / yrs) - 1; dd = (eq / eq.cummax() - 1).min()
    return f"{lab} {cagr*100:+.1f}%/yr dd {dd*100:.1f}% r/dd {cagr/abs(dd) if dd < 0 else np.nan:.2f}"


def run(market):
    cfg = CFG[market]
    C, V, DV = load(market)
    print(f"R| {market} stocks {C.shape[1]}, with any dividend {(DV.sum() > 0).sum()}, to {C.index[-1].date()}", flush=True)
    M = C.index.to_period("M")
    me = pd.Series(C.index, index=C.index).groupby(M).last()
    Cm = C.ffill(limit=5).loc[me.values]; Cm.index = me.index
    paid = (DV > 0).groupby(M).any()  # ex-date in month
    val = (C * V).rolling(60, min_periods=40).median().loc[me.values]; val.index = me.index
    ret = Cm.pct_change(fill_method=None).shift(-1)  # next month's return, decided at this month-end
    b = yf.download(cfg["bench"], start="2008-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    b.index = pd.to_datetime(b.index).tz_localize(None)
    bm = b.groupby(b.index.to_period("M")).last().pct_change().shift(-1)
    P = {k: {} for k in ("pred12", "pred12or6", "pred12 large", "payers", "nonpred payers", "all", "payers large")}
    for i, m in enumerate(me.index):
        if i < 13 or i >= len(me.index) - 1 or m < pd.Period("2010-01", "M"):
            continue
        nxt = m + 1
        ok = (val.loc[m] >= cfg["minval"]) & (Cm.loc[m] >= cfg["minpx"]) & ret.loc[m].notna()
        liq = ok[ok].index
        if len(liq) < 30:
            continue
        p12 = paid.loc[nxt - 12, liq] if (nxt - 12) in paid.index else pd.Series(False, index=liq)
        p6 = paid.loc[nxt - 6, liq] if (nxt - 6) in paid.index else pd.Series(False, index=liq)
        last12 = paid.loc[(paid.index > m - 12) & (paid.index <= m), liq].any()
        big = val.loc[m, liq].nlargest(cfg["top"]).index
        sets = {"pred12": p12[p12].index, "pred12or6": (p12 | p6)[(p12 | p6)].index,
                "pred12 large": p12[p12].index.intersection(big), "payers": last12[last12].index,
                "nonpred payers": last12[last12 & ~p12].index, "all": liq, "payers large": last12[last12].index.intersection(big)}
        for k, s in sets.items():
            P[k][nxt] = list(s)
    R = {}
    for k, pk in P.items():
        rows = []; prev = set()
        for nxt, s in sorted(pk.items()):
            m = nxt - 1
            if not s:
                rows.append((nxt, 0.0)); prev = set(); continue
            r = ret.loc[m, s].clip(-0.9, 3).mean()
            cur = set(s); turn = len(cur ^ prev) / max(len(cur), 1) if prev else 1.0
            rows.append((nxt, r - cfg["cost"] * min(turn, 2.0))); prev = cur
        R[k] = pd.Series(dict(rows)).sort_index()
        n = np.mean([len(v) for v in pk.values()]) if pk else 0
        R[k].attrs["n"] = n
    R["index"] = pd.Series({p + 1: v for p, v in bm.items()}).reindex(R["pred12"].index)
    last = R["pred12"].index.max()
    for k, r in R.items():
        tr, te, l12 = r[r.index < pd.Period("2023-01", "M")], r[r.index >= pd.Period("2023-01", "M")], r[r.index > last - 12]
        yr = r.groupby(r.index.year).apply(lambda x: (1 + x).prod() - 1) * 100
        ys = " ".join(f"{y}:{v:+.0f}" for y, v in sorted(yr.items(), reverse=True))
        print(f"R| {market} {k:15s} avg names {r.attrs.get('n', 0):.0f} | {stats(tr, 'TRAIN')} | {stats(te, 'TEST')} | "
              f"L12 {((1 + l12).prod() - 1)*100:+.1f}% | {ys}", flush=True)
    for k, base in (("pred12", "payers"), ("pred12", "nonpred payers"), ("pred12 large", "payers large"), ("pred12or6", "payers")):
        s = (R[k] - R[base]).dropna()
        for lab, part in (("TRAIN", s[s.index < pd.Period("2023-01", "M")]), ("TEST", s[s.index >= pd.Period("2023-01", "M")]),
                          ("L12", s[s.index > last - 12])):
            t = part.mean() / (part.std() / np.sqrt(len(part))) if len(part) > 2 and part.std() > 0 else np.nan
            print(f"R| {market} spread {k} - {base} {lab}: {part.mean()*100:+.2f}%/month t {t:.1f} n {len(part)}", flush=True)
    a = pd.concat([R["pred12"], R["index"]], axis=1).dropna()
    print(f"R| {market} corr pred12 vs index {a.corr().iloc[0, 1]:.2f}", flush=True)


if __name__ == "__main__":
    for mk in (os.environ.get("MARKET") or "US,ASX").split(","):
        run(mk)
