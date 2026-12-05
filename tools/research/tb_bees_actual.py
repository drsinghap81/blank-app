"""5 Dec 2026 (Amritpal: "Have you tested with actual bees"): the 26 Nov cash test moved BANKBEES / NIFTYBEES WITH the futures signals
(futures price moves). Here the live Top Bottom engine runs on the ACTUAL ETF prices (Yahoo BANKBEES.NS / NIFTYBEES.NS daily OHLC, split
adjusted): its own tops / bottoms, buffer 0.05%, index rules 1/2/2, buy only, entry-day stop booked at the stop (validated) and the
realistic 'intraday' version, cost 0.1% a round trip (ETF brokerage + STT + spread). Compared with the same engine on the futures, buy only.
Compounded per trade at 1x (whole account in each trade); also at 0.25% risk a trade (weight = 0.25% / 2% max stop = 12.5%).
Windows newest first."""
import os, sys
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import topbottom_backtest as tbb  # noqa: E402


def etf(t):
    d = yf.download(t, start="2010-06-01", auto_adjust=True, progress=False)
    d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]
    d = d[["Open", "High", "Low", "Close"]].dropna(); d.index = pd.to_datetime(d.index).tz_localize(None)
    r = d.Close.pct_change().abs()
    return d[(d.High >= d.Low) & (d.Close > 0)], int((r > 0.15).sum())


def fut(sym):
    x = pd.read_csv(f"data/futures/{sym}.csv", parse_dates=["Date"]).set_index("Date")[["Open", "High", "Low", "Close"]].dropna()
    return x[(x.High >= x.Low) & (x.index >= "2010-06-01")]


def stats(t, cost, a, b, w=1.0):
    t = t[(pd.to_datetime(t.EntryDate) >= a) & (pd.to_datetime(t.EntryDate) <= b)]
    if not len(t):
        return "no trades"
    r = (t.Pct / 100 - cost) * w
    eq = (1 + r).cumprod(); yrs = max((pd.Timestamp(b) - pd.Timestamp(a)).days / 365.25, 0.1)
    cagr = eq.iloc[-1] ** (1 / yrs) - 1; dd = (eq / eq.cummax().clip(lower=1) - 1).min()
    pf = r[r > 0].sum() / max(1e-9, -r[r <= 0].sum())
    return f"{len(t)} tr win {(r > 0).mean() * 100:.0f}% PF {pf:.2f} | {cagr * 100:+.1f}%/yr worst {dd * 100:.1f}%"


end = pd.Timestamp.today().normalize()
W = [("last 1y", end - pd.Timedelta(days=365)), ("last 3y", end - pd.Timedelta(days=3 * 365)), ("since 2021", pd.Timestamp("2021-01-01")),
     ("since 2017", pd.Timestamp("2017-01-01")), ("since 2011", pd.Timestamp("2011-01-01"))]
for name, tk, fsym in (("Bank Nifty", "BANKBEES.NS", "BANKNIFTY"), ("Nifty", "NIFTYBEES.NS", "NIFTY")):
    e, jumps = etf(tk); f = fut(fsym)
    print(f"R| {name}: {tk} {e.index[0].date()}..{e.index[-1].date()} ({len(e)} days, {jumps} days moving >15% = data glitches to check)", flush=True)
    for fill in ("stop", "intraday"):
        P = tbb.Params(mode="live", buffer_pct=0.05, day_sl_pct=1.0, max_sl_pct=2.0, be_pct=2.0, gap_pct=1.0, long_only=True, day_sl_fill=fill)
        te = tbb.run_live(e, P); tf = tbb.run_live(f, P)
        for w, a in W:
            print(f"R| {name} [{fill} stop] {w}: BEES actual {stats(te, 0.001, a, end)} || futures {stats(tf, 0.0005, a, end)} || "
                  f"BEES at 0.25% risk {stats(te, 0.001, a, end, w=0.125)}", flush=True)
        y = te.assign(Y=pd.to_datetime(te.EntryDate).dt.year, R=te.Pct / 100 - 0.001).groupby("Y").R.apply(lambda s: (1 + s).prod() - 1)
        yf_ = tf.assign(Y=pd.to_datetime(tf.EntryDate).dt.year, R=tf.Pct / 100 - 0.0005).groupby("Y").R.apply(lambda s: (1 + s).prod() - 1)
        print(f"R| {name} [{fill} stop] by year BEES: {', '.join(f'{k} {v * 100:+.0f}' for k, v in y.sort_index(ascending=False).items())}", flush=True)
        print(f"R| {name} [{fill} stop] by year futures: {', '.join(f'{k} {v * 100:+.0f}' for k, v in yf_.sort_index(ascending=False).items())}", flush=True)
    # same days? how many BEES trades line up with a futures trade (entry within 1 day, same side)
    fd = set(pd.to_datetime(tf.EntryDate).dt.date)
    near = sum(any(abs((d - x).days) <= 1 for x in fd) for d in pd.to_datetime(te.EntryDate).dt.date)
    print(f"R| {name}: {near} of {len(te)} BEES entries within a day of a futures entry", flush=True)
