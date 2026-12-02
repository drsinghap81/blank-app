"""Bear ETFs bought on the INDEX's own downtrend, alone and as a hedge (2 Dec 2026, Amritpal: "How can we use them" -> "Backtest it").
Pairs (long ETF = the index, total return; bear ETF = its -1x): SPY/SH, QQQ/PSQ, DIA/DOG, IWM/RWM, IOZ.AX/BEAR.AX. Yahoo adjusted prices
from the bear ETF's first day. Signals on the long ETF's chart:
  WK  Stage 4: a weekly close below a FALLING 30-week SMA -> buy the bear ETF at the next week's first open; out at the next open after
      a weekly close back above the 30-week SMA
  DY  daily: close under the 200-day SMA and EMA 9 < EMA 21 -> buy next open; out after a close with EMA 9 > EMA 21 or above the 200-day
0.2% a side. Part 1: the bear ETF trades on their own (trades, win, avg, compounded, time in, by year).
Part 2: hedge on a long book = the long ETF held all the time (stand-in for a fully invested long portfolio), plus the bear ETF at 15% /
30% of the book while the signal is on; compared with simply holding, and with SELLING the long ETF to cash (2%/yr) while the
signal is on. Daily rebalanced weights. Periods: since the bear ETF listed, 2017+, last 3 years. Prints R| lines."""
import numpy as np
import pandas as pd
import yfinance as yf

PAIRS = [("SPY", "SH"), ("QQQ", "PSQ"), ("DIA", "DOG"), ("IWM", "RWM"), ("IOZ.AX", "BEAR.AX")]
COST, CASH = 0.002, 0.02


def signals(c):
    wk = c.resample("W-FRI").last().dropna(); s30 = wk.rolling(30).mean()
    on_w = pd.Series(np.nan, index=wk.index)
    on_w[(wk < s30) & (s30 < s30.shift(4))] = 1.0; on_w[wk > s30] = 0.0
    on_w = on_w.ffill().fillna(0)
    # applies from the first trading day AFTER the week closes
    wk_on = on_w.reindex(c.index).ffill().shift(1).fillna(0)          # known at Friday's close, acted on from Monday
    e9, e21, s200 = c.ewm(span=9, adjust=False).mean(), c.ewm(span=21, adjust=False).mean(), c.rolling(200).mean()
    st = pd.Series(np.nan, index=c.index); st[(c < s200) & (e9 < e21)] = 1.0; st[(e9 > e21) | (c > s200)] = 0.0
    dy_on = st.ffill().fillna(0).shift(1).fillna(0)
    return {"WK": wk_on, "DY": dy_on}


def trades(on, b_open, b_close):
    T = []; inpos = False
    for i in range(1, len(on)):
        if on.iloc[i] and not inpos:
            inpos = True; e = b_open.iloc[i]; d0 = on.index[i]
        elif not on.iloc[i] and inpos:
            inpos = False; T.append(dict(d=d0, dx=on.index[i], ret=b_open.iloc[i] / e - 1 - 2 * COST))
    if inpos:
        T.append(dict(d=d0, dx=on.index[-1], ret=b_close.iloc[-1] / e - 1 - 2 * COST, open=True))
    return pd.DataFrame(T)


def perf(r):
    eq = (1 + r).cumprod(); yrs = (r.index[-1] - r.index[0]).days / 365.25
    return (eq.iloc[-1] ** (1 / yrs) - 1) * 100, (eq / eq.cummax() - 1).min() * 100


def main():
    tick = sorted({t for p in PAIRS for t in p})
    X = yf.download(tick, period="max", auto_adjust=True, progress=False, group_by="ticker")
    for L, B in PAIRS:
        a = X[L].dropna(subset=["Close"]); b = X[B].dropna(subset=["Close"])
        ix = a.index.intersection(b.index); a = a.loc[ix]; b = b.loc[ix]
        if len(ix) < 500:
            print(f"R| {L}/{B}: too short", flush=True); continue
        S = signals(a.Close)
        ra, rb = a.Close.pct_change().fillna(0), b.Close.pct_change().fillna(0)
        print(f"R| ===== {L} with {B} ({ix[0].date()} .. {ix[-1].date()})", flush=True)
        for nm, on in S.items():
            T = trades(on, b.Open, b.Close)
            if len(T):
                yr = T.groupby(T.d.dt.year).ret.apply(lambda s: (1 + s).prod() - 1)
                print(f"R|   {nm} bear-ETF trades: {len(T)}, win {(T.ret > 0).mean() * 100:.0f}%, avg {T.ret.mean() * 100:+.1f}%, all {((1 + T.ret).prod() - 1) * 100:+.0f}%, "
                      f"in the market {on.mean() * 100:.0f}% | by entry year " + " ".join(f"{y}:{v * 100:+.0f}" for y, v in yr.items()), flush=True)
            for a0, lab in ((ix[0], "all"), (pd.Timestamp("2017-01-01"), "2017+"), (ix[-1] - pd.DateOffset(years=3), "last 3y")):
                m = ra.index >= a0; o = on[m]; flips = o.diff().abs().fillna(0)
                hold = perf(ra[m])
                h15 = perf(ra[m] + 0.15 * o * rb[m] - 0.15 * flips * COST)
                h30 = perf(ra[m] + 0.30 * o * rb[m] - 0.30 * flips * COST)
                cash = perf(ra[m] * (1 - o) + o * CASH / 252 - flips * COST)
                print(f"R|   {nm} {lab:7} hold {hold[0]:+5.1f}%/{hold[1]:6.1f}% | +15% bear {h15[0]:+5.1f}%/{h15[1]:6.1f}% | +30% bear {h30[0]:+5.1f}%/{h30[1]:6.1f}% "
                      f"| sell to cash {cash[0]:+5.1f}%/{cash[1]:6.1f}%", flush=True)


if __name__ == "__main__":
    main()
