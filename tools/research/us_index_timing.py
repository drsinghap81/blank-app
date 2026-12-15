"""Edge Scout 16 Dec 2026, P2 + P3 (public ideas, US + ASX index ETFs).
P2 VIX term-structure gate (Johnson 2017 JFQA): in when VIX / VIX3M < threshold (0.90 / 0.95 / 1.00), else cash; acted on at
   the NEXT close (US); ASX acts at the ASX close after the US close the signal came from (ASX date > US signal date).
   Compared with buy and hold, the 200-day SMA gate (same lag) and both combined. Switch cost 0.02% US, 0.1% ASX. Cash 0.
P3 Night effect (Cliff, Cooper & Gulen 2008): buy the close, sell the next open; every night / above 200-day SMA / Mon-Thu
   nights; vs buy and hold, daytime-only, random nights (same count). Round trip US 0.02% and 0.04%, ASX 0.1%.
Train 2008-22, test 2023+, last 12 months. Prints R| lines."""
import numpy as np
import pandas as pd
import yfinance as yf


def dl(t, cols=("Open", "Close")):
    d = yf.download(t, start="2006-01-01", auto_adjust=True, progress=False)
    out = pd.DataFrame({c: d[c].squeeze() for c in cols}).dropna()
    out.index = pd.to_datetime(out.index).tz_localize(None)
    return out[(out > 0).all(axis=1)]


def st(r, lab):
    r = r.dropna()
    if len(r) < 50:
        return f"{lab} n/a"
    eq = (1 + r).cumprod(); yrs = len(r) / 252
    cagr = eq.iloc[-1] ** (1 / yrs) - 1; dd = (eq / eq.cummax() - 1).min()
    return f"{lab} {cagr*100:+.1f}%/yr dd {dd*100:.1f}% r/dd {cagr/abs(dd) if dd < 0 else np.nan:.2f}"


def line(name, r, extra=""):
    last = r.index.max(); l12 = r[r.index > last - pd.Timedelta(days=365)]
    yr = r.groupby(r.index.year).apply(lambda x: (1 + x).prod() - 1) * 100
    ys = " ".join(f"{y}:{v:+.0f}" for y, v in sorted(yr.items(), reverse=True) if y >= 2016)
    print(f"R| {name:42s} | {st(r[r.index < '2023-01-01'], 'TRAIN')} | {st(r[r.index >= '2023-01-01'], 'TEST')} | "
          f"L12 {((1 + l12).prod() - 1)*100:+.1f}% {extra} | {ys}", flush=True)


def gate_ret(px, pos, cost):
    """pos: 0/1 series aligned to px index, position held over day t (decided before). Returns daily returns net of switch cost."""
    r = px.pct_change().fillna(0) * pos
    sw = pos.diff().abs().fillna(0)
    return r - sw * cost


def p2():
    vix = dl("^VIX", ("Close",)).Close; v3 = dl("^VIX3M", ("Close",)).Close
    ratio = (vix / v3).dropna()
    print(f"R| P2 VIX/VIX3M from {ratio.index[0].date()}, median {ratio.median():.2f}, share >= 1: {(ratio >= 1).mean()*100:.0f}%", flush=True)
    for t, cost, asx in (("SPY", 0.0002, False), ("QQQ", 0.0002, False), ("IWM", 0.0002, False), ("^AXJO", 0.001, True), ("STW.AX", 0.001, True)):
        px = dl(t).Close
        px = px[px.index >= ratio.index[0]]
        sma = px.rolling(200).mean()
        if asx:
            # last US close strictly before the ASX date
            rs = ratio.reindex(px.index.union(ratio.index)).ffill().shift(1).reindex(px.index)
            sig_sma = (px > sma).shift(2)
            lag = lambda s: s  # noqa: E731  (ratio already lagged one US session -> acted at this ASX close, held from next day)
            rs = rs.shift(1)
        else:
            rs = ratio.reindex(px.index).ffill().shift(2)   # signal at close t, act at close t+1, hold from t+1 to t+2
            sig_sma = (px > sma).shift(2)
            lag = lambda s: s  # noqa: E731
        bh = px.pct_change().fillna(0)
        line(f"P2 {t} buy and hold", bh)
        s200 = lag(sig_sma.fillna(False).astype(float))
        line(f"P2 {t} 200d gate", gate_ret(px, s200, cost), f"in {s200.mean()*100:.0f}% sw/yr {s200.diff().abs().sum()/ (len(px)/252):.0f}")
        for th in (0.90, 0.95, 1.00):
            g = (rs < th).astype(float).where(rs.notna(), 1.0)
            line(f"P2 {t} VIX gate <{th:.2f}", gate_ret(px, g, cost), f"in {g.mean()*100:.0f}% sw/yr {g.diff().abs().sum()/(len(px)/252):.0f}")
            both = g * s200
            line(f"P2 {t} VIX<{th:.2f} AND 200d", gate_ret(px, both, cost), f"in {both.mean()*100:.0f}%")


def p3():
    rng = np.random.default_rng(7)
    for t, costs in (("SPY", (0.0002, 0.0004)), ("QQQ", (0.0002, 0.0004)), ("IWM", (0.0002, 0.0004)), ("STW.AX", (0.001,)), ("^AXJO", (0.001,))):
        d = dl(t); d = d[d.index >= "2007-01-01"]
        night = (d.Open / d.Close.shift(1) - 1).fillna(0)   # held from previous close to today's open
        day = d.Close / d.Open - 1
        sma_ok = (d.Close > d.Close.rolling(200).mean()).shift(1).fillna(False)
        mon_thu = pd.Series(d.index.dayofweek, index=d.index).shift(1) <= 3   # entry day Mon-Thu
        mon_thu = mon_thu & ((d.index.to_series().diff().dt.days) == 1)
        line(f"P3 {t} buy and hold", d.Close.pct_change().fillna(0))
        line(f"P3 {t} daytime only (no cost)", day)
        for c in costs:
            line(f"P3 {t} night every, cost {c*100:.2f}%", night - c)
            line(f"P3 {t} night >200d, cost {c*100:.2f}%", (night - c) * sma_ok)
            line(f"P3 {t} night Mon-Thu, cost {c*100:.2f}%", (night - c) * mon_thu)
        a = pd.concat([night.resample("ME").apply(lambda x: (1 + x).prod() - 1), d.Close.resample("ME").last().pct_change()], axis=1).dropna()
        print(f"R| P3 {t} avg night gross {night.mean()*1e4:+.2f}bp (train {night[:'2022'].mean()*1e4:+.2f} / test {night['2023':].mean()*1e4:+.2f});"
              f" day {day.mean()*1e4:+.2f}bp; monthly corr night vs B&H {a.corr().iloc[0,1]:.2f}", flush=True)
        # random-nights baseline: same count of nights, any random half of days (gross daily close-to-close halves)
        cc = d.Close.pct_change().fillna(0)
        for s in range(3):
            pick = pd.Series(rng.random(len(cc)) < 0.5, index=cc.index)
            line(f"P3 {t} random half of days seed{s} (cost {costs[0]*100:.2f}%)", (cc - costs[0]) * pick)


if __name__ == "__main__":
    p2()
    p3()
