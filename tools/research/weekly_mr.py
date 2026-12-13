"""Edge Scout 14 Dec 2026, P2: Connors-style oversold dip-buy on WEEKLY candles, NSE + US. Textbook rule (Connors &
Alvarez, RSI(2) in an uptrend) moved to weekly bars so the average move is bigger than delivery costs.

Universe: NSE 20-day value >= Rs 25 cr, price >= 50; US >= $50 m/day, price >= $10 (today's listed stocks: survivors).
Setup (Friday close): close > 40-week SMA and the SMA higher than 4 weeks ago; weekly RSI(2) < T (5 / 10 / 20).
Entry : next week's open. Exit: next week's open after a weekly close > 5-week SMA, or after 8 weeks.
Stops : none (Connors) | a weekly close below entry - 2 x 10-week ATR (exit next open).
Portfolio: 10 slots x 10%, lowest RSI first; 0.4% round trip NSE, 0.1% US.
Baseline: a random eligible uptrend stock bought the same week, held the same number of weeks.
Also the monthly correlation with a plain 12-1 momentum top-25 basket (no costs, for correlation only)."""
import numpy as np
import pandas as pd
import yfinance as yf

from es_common import PILOT, load_panel, portfolio, report

CFG = dict(NSE=dict(cost=0.004, minval=2.5e8, minpx=50, bench="^NSEI"), US=dict(cost=0.001, minval=5e7, minpx=10, bench="SPY"))


def weekly(P):
    g = P["C"].index.to_period("W-FRI")
    last = pd.Series(P["C"].index, index=P["C"].index).groupby(g).last()
    O = P["O"].groupby(g).first(); H = P["H"].groupby(g).max(); L = P["L"].groupby(g).min(); C = P["C"].groupby(g).last()
    val = (P["C"] * P["V"]).rolling(20, min_periods=15).mean().groupby(g).last()
    for x in (O, H, L, C, val):
        x.index = pd.DatetimeIndex(last.values)
    return O, H, L, C, val


def rsi2(C):
    d = C.diff(); up = d.clip(lower=0); dn = (-d).clip(lower=0)
    a = up.ewm(alpha=0.5, adjust=False).mean(); b = dn.ewm(alpha=0.5, adjust=False).mean()
    return 100 - 100 / (1 + a / b.replace(0, np.nan))


def run(market):
    cfg = CFG[market]
    P = load_panel(market, start="2013-01-01", limit=300 if PILOT else None)
    O, H, L, C, val = weekly(P)
    idx = C.index; Ov, Cv = O.values, C.values
    s40 = C.rolling(40, min_periods=40).mean(); s5 = C.rolling(5, min_periods=5).mean().values
    up = ((C > s40) & (s40 > s40.shift(4))).values
    liq = ((val >= cfg["minval"]) & (C >= cfg["minpx"])).values
    pc = C.shift(1)
    tr_ = np.maximum(H - L, np.maximum((H - pc).abs(), (L - pc).abs()))
    atr = tr_.rolling(10, min_periods=8).mean().values
    R2 = rsi2(C).values
    elig = up & liq
    print(f"R| {market} stocks {C.shape[1]} weeks {len(idx)} {idx[0].date()}..{idx[-1].date()}", flush=True)
    n = len(idx)

    def trades(T_, stop, rand=False, seed=1):
        rg = np.random.default_rng(seed); out = []
        ws, js = np.where(elig & (R2 < T_))
        for w, j in zip(ws, js):
            e = w + 1
            if e >= n or not np.isfinite(Ov[e, j]):
                continue
            px = Ov[e, j]; sl = px - 2 * atr[w, j] if stop else -np.inf
            x = None
            for k in range(e, min(e + 8, n - 1)):
                if not np.isfinite(Cv[k, j]):
                    continue
                if Cv[k, j] > s5[k, j] or Cv[k, j] < sl:
                    x = k + 1; break
            if x is None:
                x = min(e + 8, n - 1)
            jj = j
            if rand:
                ok = np.where(elig[w] & np.isfinite(Ov[e]) & np.isfinite(Ov[min(x, n - 1)]))[0]
                if not len(ok):
                    continue
                jj = int(rg.choice(ok)); px = Ov[e, jj]
            xp = Ov[x, jj] if np.isfinite(Ov[x, jj]) else Cv[x - 1, jj]
            out.append(dict(e=e, x=x, j=jj, px=px, xp=xp, stop=0, rk=-R2[w, j] if not rand else rg.random()))
        return out
    for T_ in (5, 10, 20):
        for stop in (False, True):
            name = f"{market} weekly RSI2<{T_} {'2ATR stop' if stop else 'no stop'}"
            T = trades(T_, stop)
            eq, tr = portfolio(C, T, cfg["cost"], slots=10, equal=True, start="2016-01-01")
            report(name, eq, tr)
            if T_ == 10:
                for sd in (1, 2):
                    eqr, trr = portfolio(C, trades(T_, stop, rand=True, seed=sd), cfg["cost"], slots=10, equal=True, start="2016-01-01")
                    report(f"{market} RANDOM uptrend stock same weeks/holds (RSI2<10 {'stop' if stop else 'no stop'}) seed{sd}", eqr, trr)
            if T_ == 10 and not stop:
                m_mr = eq.resample("ME").last().pct_change()
    # plain 12-1 momentum top 25 (monthly, no costs) for correlation
    me = C.resample("ME").last(); mval = val.resample("ME").last(); r = me.pct_change()
    mom = me.shift(1) / me.shift(12) - 1
    ok = (mval >= cfg["minval"] / 5) & (me >= cfg["minpx"])
    rets = []
    for i in range(12, len(me) - 1):
        s = mom.iloc[i].where(ok.iloc[i]).dropna().nlargest(25).index
        rets.append((me.index[i + 1], r.iloc[i + 1][s].mean()))
    mm = pd.Series(dict(rets))
    j = pd.concat([m_mr.rename("mr"), mm.rename("mom")], axis=1).dropna()
    j = j[j.index >= "2016-01-01"]
    print(f"R| {market} monthly correlation weekly-RSI2<10 vs 12-1 momentum top 25: {j.mr.corr(j.mom):.2f} (n {len(j)})", flush=True)
    b = yf.download(cfg["bench"], start="2016-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    b.index = pd.to_datetime(b.index).tz_localize(None)
    report(f"{market} index {cfg['bench']}", b, pd.DataFrame(columns=["d", "r", "R"]))


if __name__ == "__main__":
    for m in ("NSE", "US"):
        run(m)
