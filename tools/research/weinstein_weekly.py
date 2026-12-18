"""Edge Scout 19 Dec 2026, P5: Stan Weinstein's Stage 2 breakout on weekly candles (rules from public summaries of 'Secrets for
Profiting in Bull and Bear Markets'), NSE + US. Textbook idea only.
Friday close: above the prior N-week high (30 / 52); above a 30-week SMA that is not falling (vs 4 weeks ago); a close below the SMA
within the last 26 weeks; volume >= V x its 10-week average (2; check 1.5 / 3); Mansfield RS > 0; index above its 30-week SMA.
Buy next week's open; stop under the 8-week low (skip if > 15% away; weekly closes, out next open); trail 30- or 10-week SMA close.
10 slots x 10%, highest RS first; 0.4% NSE, 0.1% US round trip. Random baseline: a liquid stock above its rising 30-week SMA, same
weeks and holds. Survivors-only universe. Prints R| lines."""
import numpy as np
import pandas as pd
import yfinance as yf

from es_common import PILOT, load_panel, portfolio, report
from weekly_mr import weekly

CFG = dict(NSE=dict(cost=0.004, minval=5e7, minpx=50, bench="^NSEI"), US=dict(cost=0.001, minval=2e7, minpx=10, bench="SPY"))


def run(market):
    cfg = CFG[market]; P = load_panel(market, start="2013-01-01", limit=300 if PILOT else None)
    O, H, L, C, val = weekly(P); g = P["C"].index.to_period("W-FRI"); V = P["V"].groupby(g).sum(); V.index = C.index
    if P["C"].index[-1].dayofweek < 4:
        print(f"R| {market} last weekly bar is partial ({P['C'].index[-1].date()})", flush=True)
    b = yf.download(cfg["bench"], start="2012-06-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna(); b.index = pd.to_datetime(b.index).tz_localize(None)
    bw = b.reindex(C.index, method="ffill")
    s30 = C.rolling(30, min_periods=30).mean(); s10 = C.rolling(10, min_periods=10).mean()
    rising = (C > s30) & (s30 >= s30.shift(4)); liq = (val >= cfg["minval"]) & (C >= cfg["minpx"])
    ratio = C.div(bw, axis=0); rs = ratio / ratio.rolling(52, min_periods=45).mean() - 1
    early = (C < s30).astype(float).rolling(26, min_periods=1).max() > 0
    gate = (bw > bw.rolling(30).mean()).values[:, None]
    vr = V / V.shift(1).rolling(10, min_periods=8).mean(); low8 = L.rolling(8, min_periods=6).min()
    base = (rising & liq & early & (rs > 0) & ((C - low8) / C <= 0.15)).values & gate
    Cv, Ov, stv, rv = C.values, O.values, low8.values, rs.values; n = len(C); pool = (rising & liq).values
    print(f"R| {market} stocks {C.shape[1]} weeks {n} {C.index[0].date()}..{C.index[-1].date()}", flush=True)

    def trades(N, vm, trail, seed=None):
        hh = H.shift(1).rolling(N, min_periods=N).max(); sig = base & (C > hh).values & (vr >= vm).values
        tl = (s30 if trail == 30 else s10).values; rg = np.random.default_rng(seed or 0); out = []
        for w, j in zip(*np.where(sig)):
            e = w + 1
            if e >= n or not np.isfinite(Ov[e, j]):
                continue
            x = None
            for k in range(e, n - 1):
                if np.isfinite(Cv[k, j]) and (Cv[k, j] < tl[k, j] or Cv[k, j] < stv[w, j]):
                    x = k + 1; break
            closed = x is not None; x = x if closed else n - 1; jj = j; st = stv[w, j]; px = Ov[e, j]
            if seed:
                ok = np.where(pool[w] & np.isfinite(Ov[e]) & np.isfinite(Cv[x]))[0]
                if not len(ok):
                    continue
                jj = int(rg.choice(ok)); px = Ov[e, jj]; st = 0
            elif st >= px:
                continue
            xp = Ov[x, jj] if closed and np.isfinite(Ov[x, jj]) else Cv[x, jj]
            out.append(dict(e=e, x=x, j=jj, px=px, xp=xp, stop=st, rk=rg.random() if seed else rv[w, j]))
        return out
    for N in (30, 52):
        for trail in (30, 10):
            for vm in (2, 1.5, 3):
                T = trades(N, vm, trail); eq, tr = portfolio(C, T, cfg["cost"], slots=10, equal=True, start="2016-01-01")
                report(f"{market} N{N} trail{trail} vol{vm}" + ("" if vm == 2 else " (neighbour)"), eq, tr)
            for sd in (1, 2, 3):
                eq, tr = portfolio(C, trades(N, 2, trail, seed=sd), cfg["cost"], slots=10, equal=True, start="2016-01-01")
                report(f"{market} RANDOM for N{N} trail{trail} seed{sd}", eq, tr)
    bb = bw[bw.index >= "2016-01-01"]
    report(f"{market} index {cfg['bench']} (weekly closes)", bb, pd.DataFrame(columns=["d", "r", "R"]))


if __name__ == "__main__":
    for m in ("NSE", "US"):
        run(m)
