"""Edge Scout 13 Dec 2026, P2: overnight-return momentum ("A tug of war: overnight versus intraday expected returns",
Lou, Polk & Skouras 2019, JFE). Each day's return = overnight (open / prev close) x daytime (close / open).
Each month-end: liquid stocks (NSE 60-day median value >= Rs 5 cr, price >= 20; US >= $20 m, price >= $5).
Rank by the last 12 months' summed overnight log return (and daytime); hold top 25 equal weight to next month-end.
Compared: plain 12-1 momentum top 25, top-25 daytime, bottom-25 overnight, 25 random (3 seeds), and
top-20% 12-1 momentum AND top half by overnight (25 best overnight within that set); each also with an index > 200-day
gate. Costs on turnover: NSE 0.4% per side, US 0.1% per side. Close-to-close month-end fills. Survivors only."""
import os

import numpy as np
import pandas as pd
import yfinance as yf

from es_common import PILOT, load_panel, report

CFG = dict(NSE=dict(cost=0.004, minval=5e7, minpx=20, bench="^NSEI"), US=dict(cost=0.001, minval=2e7, minpx=5, bench="SPY"))


def run(market):
    cfg = CFG[market]
    P = load_panel(market, start="2013-01-01", limit=300 if PILOT else None, cols="OHLCV")
    C = P["C"].ffill(limit=5); O = P["O"]; V = P["V"]
    print(f"R| {market} stocks {C.shape[1]} to {C.index[-1].date()}", flush=True)
    pc = P["C"].shift(1)
    on = np.log(O / pc).clip(-0.2, 0.2)                     # overnight log return (clipped against bad prints)
    dy = np.log(P["C"] / O).clip(-0.2, 0.2)                 # daytime log return
    val = (C * V).rolling(60, min_periods=40).median()
    me = C.groupby(C.index.to_period("M")).apply(lambda x: x.index[-1]).values
    me = [pd.Timestamp(d) for d in me if d >= pd.Timestamp("2015-12-01")]
    b = yf.download(cfg["bench"], start="2013-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    b.index = pd.to_datetime(b.index).tz_localize(None); b200 = b.rolling(200).mean()
    pos_ = {d: i for i, d in enumerate(C.index)}
    K = ("overnight", "daytime", "low_overnight", "plain", "mom+overnight", "rand1", "rand2", "rand3")
    picks = {k: {} for k in K}
    oncs = on.rolling(252, min_periods=200).sum(); dycs = dy.rolling(252, min_periods=200).sum()
    for d in me:
        i = pos_[d]
        if i < 260:
            continue
        c = C.iloc[i]; ok = (val.iloc[i] >= cfg["minval"]) & (c >= cfg["minpx"])
        pret = C.iloc[i - 21] / C.iloc[i - 252] - 1
        ov = oncs.iloc[i]; dv = dycs.iloc[i]
        ok = ok & pret.notna() & ov.notna() & dv.notna()
        u = pret[ok]
        if len(u) < 60:
            continue
        ovu = ov[ok]; dvu = dv[ok]
        picks["overnight"][d] = list(ovu.nlargest(25).index)
        picks["low_overnight"][d] = list(ovu.nsmallest(25).index)
        picks["daytime"][d] = list(dvu.nlargest(25).index)
        picks["plain"][d] = list(u.nlargest(25).index)
        top = u[u >= u.quantile(0.8)].index
        sub = ovu[top]; sub = sub[sub >= ovu.median()]
        picks["mom+overnight"][d] = list(sub.nlargest(25).index)
        for s in (1, 2, 3):
            rng = np.random.default_rng(hash((s, d.toordinal())) % 2**32)
            picks[f"rand{s}"][d] = list(rng.choice(u.index, 25, replace=False))
    dates = sorted(picks["plain"])
    print(f"R| {market} months {len(dates)} from {dates[0].date()}", flush=True)

    def equity(pk, gate=False):
        eq = [1.0]; prev = set(); out_idx = [dates[0]]; tr = []
        for a, z in zip(dates[:-1], dates[1:]):
            names = pk.get(a, [])
            if gate and b.asof(a) < b200.asof(a):
                names = []
            new = set(names)
            turn = (len(new - prev) + len(prev - new)) / 25.0
            ra = (C.loc[z, names] / C.loc[a, names] - 1).fillna(0).mean() if names else 0.0
            if names and len(names) < 25:
                ra = ra * len(names) / 25.0                  # unfilled slots sit in cash
            eq.append(eq[-1] * (1 + ra) * (1 - cfg["cost"] * turn))
            out_idx.append(z); prev = new
            if names:
                tr.append((z, ra, np.nan))
        return pd.Series(eq, index=out_idx), pd.DataFrame(tr, columns=["d", "r", "R"])

    curves = {}
    for k in K:
        eq, tr = equity(picks[k]); curves[k] = eq; report(f"{market} {k} 25 monthly", eq, tr)
    for k in ("overnight", "daytime", "plain", "mom+overnight"):
        eq, tr = equity(picks[k], gate=True); report(f"{market} {k} + index>200d gate", eq, tr)
    for k in ("overnight", "mom+overnight", "daytime"):
        ov = np.mean([len(set(picks[k][d]) & set(picks["plain"][d])) / 25 for d in dates])
        cr = curves[k].pct_change().corr(curves["plain"].pct_change())
        print(f"R| {market} {k} vs plain: pick overlap {ov * 100:.0f}%, monthly return corr {cr:.2f}", flush=True)
    bb = b[b.index >= dates[0]]
    report(f"{market} benchmark {cfg['bench']}", bb, pd.DataFrame(columns=["d", "r", "R"]))


if __name__ == "__main__":
    for mk in (os.environ.get("MARKET") or "NSE,US").split(","):
        run(mk)
