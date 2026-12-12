"""Edge Scout 13 Dec 2026, P3: residual momentum (Blitz, Huij & Martens 2011, "Residual momentum", Journal of
Empirical Finance). Each month-end, for each liquid stock regress its last 36 monthly returns (min 24) on the index's
monthly return; residual momentum = sum of residuals over months t-12..t-2 / std of those residuals.
Hold the top 25 equal weight to next month-end. Compared: plain 12-1 momentum top 25, 25 random (3 seeds), each also
with an index > 200-day gate; pick overlap and monthly return correlation with plain momentum.
Filters: NSE 60-day median value >= Rs 5 cr, price >= 20; US >= $20 m, price >= $5. Costs on turnover: NSE 0.4% per
side, US 0.1% per side. Close-to-close month-end fills. Survivors only (today's listed stocks)."""
import os

import numpy as np
import pandas as pd
import yfinance as yf

from es_common import PILOT, load_panel, report

CFG = dict(NSE=dict(cost=0.004, minval=5e7, minpx=20, bench="^NSEI"), US=dict(cost=0.001, minval=2e7, minpx=5, bench="SPY"))


def run(market):
    cfg = CFG[market]
    P = load_panel(market, start="2011-01-01", limit=300 if PILOT else None, cols="CV")
    C = P["C"].ffill(limit=5); V = P["V"]
    print(f"R| {market} stocks {C.shape[1]} to {C.index[-1].date()}", flush=True)
    val = (C * V).rolling(60, min_periods=40).median()
    me_all = [pd.Timestamp(d) for d in C.groupby(C.index.to_period("M")).apply(lambda x: x.index[-1]).values]
    b = yf.download(cfg["bench"], start="2011-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    b.index = pd.to_datetime(b.index).tz_localize(None); b200 = b.rolling(200).mean()
    CM = C.loc[me_all]; RM = CM.pct_change(fill_method=None)           # monthly stock returns
    BM = pd.Series([b.asof(d) for d in me_all], index=me_all).pct_change()
    me = [d for d in me_all if d >= pd.Timestamp("2015-12-01")]
    pos_ = {d: i for i, d in enumerate(C.index)}; mpos = {d: i for i, d in enumerate(me_all)}
    K = ("residual", "plain", "rand1", "rand2", "rand3")
    picks = {k: {} for k in K}
    for d in me:
        i = pos_[d]; mi = mpos[d]
        if mi < 26:
            continue
        c = C.iloc[i]; ok = (val.iloc[i] >= cfg["minval"]) & (c >= cfg["minpx"])
        pret = C.iloc[i - 21] / C.iloc[i - 252] - 1
        ok = ok & pret.notna()
        u = pret[ok]
        if len(u) < 60:
            continue
        Y = RM.iloc[mi - 35:mi + 1][u.index]                            # last 36 monthly returns ending at d
        x = BM.iloc[mi - 35:mi + 1]
        good = Y.notna().sum() >= 24
        Y = Y.loc[:, good]
        if Y.shape[1] < 30:
            continue
        xm = x.values[:, None]; msk = Y.notna().values
        Yv = np.where(msk, Y.values, 0.0); X = np.where(msk, xm, 0.0); nn = msk.sum(0)
        mx = X.sum(0) / nn; my = Yv.sum(0) / nn
        cov = ((X - mx) * (Yv - my) * msk).sum(0); var = (((X - mx) ** 2) * msk).sum(0)
        beta = cov / np.where(var > 0, var, np.nan); alpha = my - beta * mx
        res = np.where(msk, Yv - alpha - beta * X, np.nan)
        win = res[-12:-1]                                                  # months t-12 .. t-2 (skip the last)
        sd = np.nanstd(win, axis=0, ddof=1)
        score = pd.Series(np.nansum(win, axis=0) / np.where(sd > 0, sd, np.nan), index=Y.columns)
        score = score[np.isfinite(score) & (np.sum(np.isfinite(win), axis=0) >= 9)]
        picks["residual"][d] = list(score.nlargest(25).index)
        picks["plain"][d] = list(u.nlargest(25).index)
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
            eq.append(eq[-1] * (1 + ra) * (1 - cfg["cost"] * turn))
            out_idx.append(z); prev = new
            if names:
                tr.append((z, ra, np.nan))
        return pd.Series(eq, index=out_idx), pd.DataFrame(tr, columns=["d", "r", "R"])

    curves = {}
    for k in K:
        eq, tr = equity(picks[k]); curves[k] = eq; report(f"{market} {k} 25 monthly", eq, tr)
    for k in ("residual", "plain"):
        eq, tr = equity(picks[k], gate=True); report(f"{market} {k} + index>200d gate", eq, tr)
    ov = np.mean([len(set(picks["residual"][d]) & set(picks["plain"][d])) / 25 for d in dates])
    cr = curves["residual"].pct_change().corr(curves["plain"].pct_change())
    tv = np.mean([len(set(picks["residual"][a]) - set(picks["residual"][z])) / 25 for a, z in zip(dates[:-1], dates[1:])])
    print(f"R| {market} residual vs plain: pick overlap {ov * 100:.0f}%, monthly corr {cr:.2f}, residual monthly turnover {tv * 100:.0f}%", flush=True)
    bb = b[b.index >= dates[0]]
    report(f"{market} benchmark {cfg['bench']}", bb, pd.DataFrame(columns=["d", "r", "R"]))


if __name__ == "__main__":
    for mk in (os.environ.get("MARKET") or "NSE,US").split(","):
        run(mk)
