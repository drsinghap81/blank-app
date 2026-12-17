"""Edge Scout 18 Dec 2026 (Friday, portfolio-level): three exposure overlays on a public textbook momentum basket.
Basket (as fip_momentum.py, 12 Dec): liquid stocks (NSE 60-day median value >= Rs 5 cr, price >= 20; US >= $20 m,
price >= $5), month-end top 25 by 12-month return skipping the last month, equal weight, held to the next month-end;
costs per side on turnover (NSE 0.4%, US 0.1%); exposure changes cost the same per side; cash earns nothing.
Baselines: always in; index > 200-day SMA checked at month-end; same checked daily (signal at a close, act next close).
P1  Butler failed-rally bear switch (Successful Stock Speculation, 1922, Ch. XI).
P2  Harper 'cats and dogs leading near the top' exposure cut (The Psychology of Speculation, 1926, Ch. XV).
P3  Volatility-scaled momentum (Barroso & Santa-Clara 2015, JFE).
Survivors-only universe (today's listed stocks). ENV MARKET=NSE|US (default both)."""
import os

import numpy as np
import pandas as pd
import yfinance as yf

from es_common import PILOT, load_panel, report

CFG = dict(NSE=dict(cost=0.004, minval=5e7, minpx=20, bench="^NSEI"), US=dict(cost=0.001, minval=2e7, minpx=5, bench="SPY"))
EMPTY = pd.DataFrame(columns=["d", "r", "R"])


def mar(eq, a, b):
    e = eq[(eq.index >= a) & (eq.index <= b)]
    if len(e) < 3:
        return np.nan, np.nan, np.nan
    yrs = (e.index[-1] - e.index[0]).days / 365.25
    cg = (e.iloc[-1] / e.iloc[0]) ** (1 / max(yrs, 0.05)) - 1; dd = (e / e.cummax() - 1).min()
    return cg, dd, cg / abs(dd) if dd else np.nan


def run(market):
    cfg = CFG[market]; cost = cfg["cost"]
    P = load_panel(market, start="2013-01-01", limit=300 if PILOT else None, cols="CV")
    C = P["C"].ffill(limit=5); V = P["V"]
    print(f"R| {market} stocks {C.shape[1]} to {C.index[-1].date()}", flush=True)
    val = (C * V).rolling(60, min_periods=40).median()
    me = C.groupby(C.index.to_period("M")).apply(lambda x: x.index[-1]).values
    me = [pd.Timestamp(d) for d in me if d >= pd.Timestamp("2015-12-01")]
    b = yf.download(cfg["bench"], start="2007-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    b.index = pd.to_datetime(b.index).tz_localize(None)
    pos_ = {d: i for i, d in enumerate(C.index)}
    mom, dog = {}, {}
    for d in me:
        i = pos_[d]
        if i < 260:
            continue
        c = C.iloc[i]; ok = (val.iloc[i] >= cfg["minval"]) & (c >= cfg["minpx"])
        pret = C.iloc[i - 21] / C.iloc[i - 252] - 1
        u = pret[ok & pret.notna()]
        if len(u) < 60:
            continue
        mom[d] = list(u.nlargest(25).index)
        dog[d] = list(u.nsmallest(max(10, int(len(u) * 0.10))).index)
    dates = sorted(mom)
    idx = C.index[(C.index > dates[0]) & (C.index <= dates[-1])]
    print(f"R| {market} months {len(dates)} from {dates[0].date()} days {len(idx)}", flush=True)

    def basket(pk):
        parts = []; turn = pd.Series(0.0, index=idx); prev = set()
        for a, z in zip(dates[:-1], dates[1:]):
            names = pk[a]; seg = C.loc[a:z, names].ffill()
            v = (seg / seg.iloc[0]).mean(axis=1)
            parts.append(v.pct_change().iloc[1:])
            new = set(names); n = max(len(names), 1)
            first = idx[idx > a][0]
            turn[first] = (len(new - prev) + len(prev - new)) / n; prev = new
        return pd.concat(parts).reindex(idx).fillna(0.0), turn

    R, TURN = basket(mom)
    D, _ = basket(dog)
    bi = b.reindex(C.index).ffill()
    b200 = bi.rolling(200).mean(); bmax = bi.rolling(252).max()
    bret = bi.pct_change()

    def equity(e):
        """e: exposure applied to each day's basket return (already lagged)."""
        e = e.reindex(idx).fillna(1.0).clip(0, 1)
        de = e.diff().abs().fillna(0.0)
        r = e * R - cost * TURN * e - cost * de
        return (1 + r).cumprod()

    def monthly(fn):          # decision at month-end close a, applies from the next day to z
        e = pd.Series(np.nan, index=idx)
        for a, z in zip(dates[:-1], dates[1:]):
            e[(idx > a) & (idx <= z)] = fn(a)
        return e

    def daily(flag):          # flag at close t (1 = in); trade at close t+1; applies to return day t+2
        return flag.astype(float).shift(2).reindex(idx)

    always = pd.Series(1.0, index=idx)
    gate_m = monthly(lambda a: 1.0 if bi[a] > b200[a] else 0.0)
    gate_d = daily((bi > b200))
    res = {}

    def show(tag, e, extra=""):
        eq = equity(e); res[tag] = eq
        report(f"{market} {tag}", eq, EMPTY)
        ee = e.reindex(idx).fillna(1.0)
        sw = int((ee.diff().abs() > 1e-9).sum())
        print(f"R| {market} {tag} | avg exposure {ee.mean() * 100:.0f}% days<100% {(ee < 0.999).mean() * 100:.0f}% switches {sw} {extra}", flush=True)
        return eq

    show("BASE always in", always)
    show("BASE 200d gate month-end", gate_m)
    show("BASE 200d gate daily", gate_d)

    # ---------- P1 Butler failed-rally ----------
    x = bi.values; n = len(x); hi = bmax.values; s200 = b200.values
    for X in (0.08, 0.10):
        for re_ in ("newhigh", "200d"):
            cash = np.zeros(n, bool); st = "normal"; peak = low = rh = np.nan; fails = 0; fail_day = -1
            for t in range(n):
                if np.isnan(x[t]) or np.isnan(hi[t]):
                    cash[t] = False; continue
                if st == "normal":
                    if x[t] <= (1 - X) * hi[t]:
                        st = "broken"; peak = hi[t]; low = x[t]; rh = x[t]
                elif st == "broken":
                    if x[t] > peak:
                        st = "normal"
                    elif x[t] < low:
                        low = x[t]; rh = x[t]
                    else:
                        rh = max(rh, x[t])
                        if rh >= low * 1.05 and rh < peak and x[t] <= rh * 0.95:
                            st = "cash"; fails += 1; fail_day = t
                elif st == "cash":
                    if t > fail_day and ((re_ == "newhigh" and x[t] >= hi[t]) or (re_ == "200d" and x[t] > s200[t])):
                        st = "normal"
                cash[t] = st == "cash"
            flag = pd.Series(~cash, index=C.index)
            e = daily(flag)
            fy = pd.Series(np.diff(np.r_[0, cash.astype(int)]) == 1, index=C.index)
            fy = fy[fy & (fy.index >= idx[0])]
            show(f"P1 Butler X{int(X * 100)} re-{re_}", e, f"failures {len(fy)} years {sorted(set(fy.index.year))}")

    # ---------- P2 Harper dogs leading near the high ----------
    Dv = (1 + D).cumprod(); Bv = bi.reindex(idx)
    d20 = Dv / Dv.shift(20) - 1; n20 = Bv / Bv.shift(20) - 1
    near = (bi >= 0.95 * bmax).reindex(idx)
    for K in (0.05, 0.08):
        sig = (near & ((d20 - n20) >= K)).fillna(False)
        sd = list(sig[sig].index)
        print(f"R| {market} P2 K{int(K * 100)} signal days {len(sd)} by year "
              f"{pd.Series(1, index=sd).groupby(pd.Index(sd).year).sum().to_dict() if sd else {}}", flush=True)
        act = np.zeros(len(idx), bool); sv = sig.values
        for t in range(len(idx)):
            if sv[t]:
                act[t:t + 40] = True
        for Cx in (0.0, 0.5):
            lvl = pd.Series(np.where(act, Cx, 1.0), index=idx).shift(2).fillna(1.0)
            show(f"P2 Harper K{int(K * 100)} cut-to-{int(Cx * 100)}", lvl)
            show(f"P2 Harper K{int(K * 100)} cut-to-{int(Cx * 100)} + 200d gate month-end", lvl * gate_m.fillna(1.0))

    # ---------- P3 volatility-scaled momentum ----------
    for N in (63, 126):
        for T in (0.15, 0.20, 0.25):
            def fn(a, N=N, T=T):
                h = R[R.index <= a].iloc[-N:]
                sg = h.std() * np.sqrt(252) if len(h) >= N // 2 else np.nan
                return float(min(1.0, T / sg)) if sg and np.isfinite(sg) and sg > 0 else 1.0
            e = monthly(fn)
            show(f"P3 volscale N{N} T{int(T * 100)}", e)
            show(f"P3 volscale N{N} T{int(T * 100)} + 200d gate month-end (info)", e * gate_m.fillna(1.0))

    tr0, tr1 = pd.Timestamp("2016-01-01"), pd.Timestamp("2022-12-31"); te0 = pd.Timestamp("2023-01-01"); end = idx[-1]
    for k, eq in res.items():
        a = mar(eq, tr0, tr1); t = mar(eq, te0, end); l = mar(eq, end - pd.Timedelta(days=365), end)
        print(f"R| {market} SUMMARY {k} | train {a[0] * 100:+.1f}% / {a[1] * 100:.1f}% ({a[2]:.2f}) | 2023+ {t[0] * 100:+.1f}% / "
              f"{t[1] * 100:.1f}% ({t[2]:.2f}) | 12m {l[0] * 100:+.1f}% / {l[1] * 100:.1f}%", flush=True)
    bb = bi[bi.index >= dates[0]].dropna()
    report(f"{market} benchmark {cfg['bench']}", bb, EMPTY)


if __name__ == "__main__":
    for mk in (os.environ.get("MARKET") or "NSE,US").split(","):
        run(mk)
