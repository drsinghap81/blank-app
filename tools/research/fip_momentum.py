"""Edge Scout 12 Dec 2026, P3: frog-in-the-pan momentum (Da, Gurun & Warachka 2014, "Frog in the Pan: Continuous
Information and Momentum", Review of Financial Studies). Momentum built from many small moves (smooth) persists more
than momentum built from a few big jumps.

Each month-end: liquid stocks (NSE 60-day median value >= Rs 5 cr, price >= 20; US >= $20 m, price >= $5),
PRET = 12-month return skipping the last month; keep the top 20% by PRET; ID = sign(PRET) x (%down days - %up days)
over the same window; hold the 25 lowest-ID (smoothest) names equal weight to the next month-end.
Compared: plain top-25 PRET, the 25 highest-ID (jumpiest) of the top 20%, 25 random liquid stocks (3 seeds),
and the smooth version with cash when the index is below its 200-day average.
Costs on turnover: NSE 0.4% per side, US 0.1% per side. Close-to-close month-end fills (standard for monthly tests).
Universe: today's listed stocks (survivors; flatters every variant equally). ENV MARKET=NSE|US (default both)."""
import os

import numpy as np
import pandas as pd
import yfinance as yf

from es_common import PILOT, load_panel, report

CFG = dict(NSE=dict(cost=0.004, minval=5e7, minpx=20, bench="^NSEI"), US=dict(cost=0.001, minval=2e7, minpx=5, bench="SPY"))


def run(market):
    cfg = CFG[market]
    P = load_panel(market, start="2013-01-01", limit=300 if PILOT else None, cols="CV")
    C = P["C"].ffill(limit=5); V = P["V"]
    print(f"R| {market} stocks {C.shape[1]} to {C.index[-1].date()}", flush=True)
    r1 = C.pct_change(fill_method=None)
    val = (C * V).rolling(60, min_periods=40).median()
    me = C.groupby(C.index.to_period("M")).apply(lambda x: x.index[-1]).values
    me = [pd.Timestamp(d) for d in me if d >= pd.Timestamp("2015-12-01")]
    b = yf.download(cfg["bench"], start="2013-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    b.index = pd.to_datetime(b.index).tz_localize(None); b200 = b.rolling(200).mean()
    pos_ = {d: i for i, d in enumerate(C.index)}
    picks = {k: {} for k in ("smooth", "plain", "jumpy", "rand1", "rand2", "rand3")}
    for d in me:
        i = pos_[d]
        if i < 260:
            continue
        c = C.iloc[i]; ok = (val.iloc[i] >= cfg["minval"]) & (c >= cfg["minpx"])
        pret = C.iloc[i - 21] / C.iloc[i - 252] - 1
        ok = ok & pret.notna()
        u = pret[ok]
        if len(u) < 60:
            continue
        top = u[u >= u.quantile(0.8)]
        w = r1.iloc[i - 251:i - 20][top.index]
        nd = w.notna().sum().replace(0, np.nan)
        idv = np.sign(top) * ((w < 0).sum() / nd - (w > 0).sum() / nd)
        picks["smooth"][d] = list(idv.nsmallest(25).index)
        picks["jumpy"][d] = list(idv.nlargest(25).index)
        picks["plain"][d] = list(u.nlargest(25).index)
        for s in (1, 2, 3):
            rng = np.random.default_rng(hash((s, d.toordinal())) % 2**32)
            picks[f"rand{s}"][d] = list(rng.choice(u.index, 25, replace=False))
    dates = sorted(picks["smooth"])
    print(f"R| {market} months {len(dates)} from {dates[0].date()}", flush=True)

    def equity(pk, gate=False):
        eq = [1.0]; prev = set(); out_idx = [dates[0]]; tr = []
        for a, z in zip(dates[:-1], dates[1:]):
            names = pk[a]
            if gate and b.asof(a) < b200.asof(a):
                names = []
            new = set(names)
            turn = (len(new - prev) + len(prev - new)) / 25.0
            ra = (C.loc[z, names] / C.loc[a, names] - 1).fillna(0).mean() if names else 0.0
            eq.append(eq[-1] * (1 + ra) * (1 - cfg["cost"] * turn))
            out_idx.append(z); prev = new
            if names:
                tr.append((z, ra, np.nan))
        return pd.Series(eq, index=out_idx), pd.DataFrame(tr, columns=["d", "r", "R"])

    for k in ("smooth", "plain", "jumpy", "rand1", "rand2", "rand3"):
        eq, tr = equity(picks[k]); report(f"{market} {k} 25 monthly", eq, tr)
    eq, tr = equity(picks["smooth"], gate=True); report(f"{market} smooth + index>200d gate", eq, tr)
    eq, tr = equity(picks["plain"], gate=True); report(f"{market} plain + index>200d gate", eq, tr)
    ov = np.mean([len(set(picks["smooth"][d]) & set(picks["plain"][d])) / 25 for d in dates])
    print(f"R| {market} overlap smooth vs plain picks {ov * 100:.0f}%", flush=True)
    bb = b[b.index >= dates[0]]
    report(f"{market} benchmark {cfg['bench']}", bb, pd.DataFrame(columns=["d", "r", "R"]))


if __name__ == "__main__":
    for mk in (os.environ.get("MARKET") or "NSE,US").split(","):
        run(mk)
