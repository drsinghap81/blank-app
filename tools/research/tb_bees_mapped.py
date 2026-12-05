"""5 Dec 2026: Top Bottom SIGNALS from the futures (what the bot watches), ORDERS in the actual ETF. Entry / exit prices in BANKBEES /
NIFTYBEES = the ETF's previous close x (futures fill / futures previous close) on that day - i.e. the ETF bought at the moment the
futures hit the level - then the ETF's real closes carry the trade (its own tracking, basis drift, dividends ignored). Buy only, cost 0.1%.
Data glitch days (|ETF move| > 15%: unadjusted splits) are listed and trades spanning them dropped. Windows newest first."""
import os, sys
import numpy as np, pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import topbottom_backtest as tbb  # noqa: E402
run = __import__("runpy").run_path(os.path.join(HERE, "tb_bees_actual.py"), run_name="lib") if False else None


def etf(t):
    d = yf.download(t, start="2010-06-01", auto_adjust=True, progress=False)
    d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]
    d = d[["Open", "High", "Low", "Close"]].dropna(); d.index = pd.to_datetime(d.index).tz_localize(None)
    return d


def fut(sym):
    x = pd.read_csv(f"data/futures/{sym}.csv", parse_dates=["Date"]).set_index("Date")[["Open", "High", "Low", "Close"]].dropna()
    return x[(x.High >= x.Low) & (x.index >= "2010-06-01")]


end = pd.Timestamp.today().normalize()
W = [("last 1y", end - pd.Timedelta(days=365)), ("last 3y", end - pd.Timedelta(days=3 * 365)), ("since 2021", pd.Timestamp("2021-01-01")),
     ("since 2017", pd.Timestamp("2017-01-01"))]
for name, tk, fsym in (("Bank Nifty", "BANKBEES.NS", "BANKNIFTY"), ("Nifty", "NIFTYBEES.NS", "NIFTY")):
    e = etf(tk); f = fut(fsym)
    mv = e.Close.pct_change(); bad = list(mv[mv.abs() > 0.15].index)
    print(f"R| {name}: glitch days {[str(d.date()) + f' {mv[d] * 100:+.0f}%' for d in bad]}", flush=True)
    P = tbb.Params(mode="live", buffer_pct=0.05, day_sl_pct=1.0, max_sl_pct=2.0, be_pct=2.0, gap_pct=1.0, long_only=True)
    t = tbb.run_live(f, P)
    fc = f.Close; ec = e.Close.reindex(fc.index).ffill()
    rows = []
    for _, tr in t.iterrows():
        a, b = pd.Timestamp(tr.EntryDate), pd.Timestamp(tr.ExitDate) if pd.notna(tr.get("ExitDate")) else fc.index[-1]
        if any(a < g <= b for g in bad) or a not in fc.index or b not in fc.index:
            continue
        ia, ib = fc.index.get_loc(a), fc.index.get_loc(b)
        if ia == 0 or ib == 0:
            continue
        ein = ec.iloc[ia - 1] * tr.Entry / fc.iloc[ia - 1]; eout = ec.iloc[ib - 1] * tr.Exit / fc.iloc[ib - 1]
        rows.append(dict(d=a, fut=tr.Pct / 100 - 0.0005, bees=eout / ein - 1 - 0.001))
    R = pd.DataFrame(rows)
    for w, a in W:
        x = R[R.d >= a]
        if not len(x):
            continue
        yrs = (end - a).days / 365.25
        out = []
        for col in ("fut", "bees"):
            eq = (1 + x[col]).cumprod(); cagr = eq.iloc[-1] ** (1 / yrs) - 1; dd = (eq / eq.cummax().clip(lower=1) - 1).min()
            pf = x[col][x[col] > 0].sum() / max(1e-9, -x[col][x[col] <= 0].sum())
            out.append(f"{col} {cagr * 100:+.1f}%/yr worst {dd * 100:.1f}% PF {pf:.2f}")
        diff = (x.bees - x.fut) * 100
        print(f"R| {name} {w}: {len(x)} tr | {' || '.join(out)} | BEES minus futures per trade: avg {diff.mean():+.2f}% (spread of it {diff.std():.2f}%)", flush=True)
