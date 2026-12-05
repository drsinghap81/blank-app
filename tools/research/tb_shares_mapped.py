"""5 Dec 2026 (Amritpal: "Shares"): Top Bottom stock sleeves (BEL, LT, TMPV, TCS) - SIGNALS from the stock futures (what the bots
watch), ORDERS in the actual shares (delivery, buy only). Share entry / exit = the share's previous close x (futures fill / futures
previous close); the real share closes carry the trade. Stock rules 1.5/3/3, buffer 0.05%, gap 1.5%. Costs: shares 0.25% a round trip
(STT 0.1% a side + charges), futures 0.1%. Yahoo split-adjusted closes; days moving > 25% are treated as glitches (trades over them
dropped). Per stock and the 4 together (equal sleeves, sum of trade % a year). Windows newest first."""
import os, sys
import pandas as pd, yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import topbottom_backtest as tbb  # noqa: E402

end = pd.Timestamp.today().normalize()
W = [("last 1y", end - pd.Timedelta(days=365)), ("last 2y", end - pd.Timedelta(days=730)), ("last 3y", end - pd.Timedelta(days=1095)),
     ("since 2021", pd.Timestamp("2021-01-01")), ("since 2016", pd.Timestamp("2016-01-01"))]
P = tbb.Params(mode="live", buffer_pct=0.05, day_sl_pct=1.5, max_sl_pct=3.0, be_pct=3.0, gap_pct=1.5, long_only=True)
ALL = []
for sym, tk in (("BEL", "BEL.NS"), ("LT", "LT.NS"), ("TMPV", "TMPV.NS"), ("TCS", "TCS.NS")):
    try:
        f = pd.read_csv(f"data/futures/{sym}.csv", parse_dates=["Date"]).set_index("Date")[["Open", "High", "Low", "Close"]].dropna()
    except Exception as e:  # noqa: BLE001
        print(f"R| {sym}: no futures file ({e})", flush=True); continue
    f = f[(f.High >= f.Low) & (f.index >= "2015-01-01")]
    s = yf.download(tk, start="2015-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    s.index = pd.to_datetime(s.index).tz_localize(None)
    if len(s) < 200:
        print(f"R| {sym}: share history too short on Yahoo ({len(s)} days from {s.index[0].date() if len(s) else '-'})", flush=True); continue
    mv = s.pct_change(); bad = list(mv[mv.abs() > 0.25].index)
    t = tbb.run_live(f, P); fc = f.Close; sc = s.reindex(fc.index).ffill()
    rows = []
    for _, tr in t.iterrows():
        a = pd.Timestamp(tr.EntryDate); b = pd.Timestamp(tr.ExitDate) if pd.notna(tr.get("ExitDate")) else fc.index[-1]
        if a < s.index[0] or any(a < g <= b for g in bad) or a not in fc.index or b not in fc.index:
            continue
        ia, ib = fc.index.get_loc(a), fc.index.get_loc(b)
        if ia == 0 or ib == 0 or pd.isna(sc.iloc[ia - 1]) or pd.isna(sc.iloc[ib - 1]):
            continue
        ein = sc.iloc[ia - 1] * tr.Entry / fc.iloc[ia - 1]; eout = sc.iloc[ib - 1] * tr.Exit / fc.iloc[ib - 1]
        rows.append(dict(d=a, sym=sym, fut=tr.Pct / 100 - 0.001, sh=eout / ein - 1 - 0.0025))
    R = pd.DataFrame(rows); ALL.append(R)
    print(f"R| {sym}: {len(R)} trades from {R.d.min().date() if len(R) else '-'}; glitch days {[str(g.date()) for g in bad]}", flush=True)
    for w, a in W:
        x = R[R.d >= a]; yrs = (end - a).days / 365.25
        if len(x):
            pf = lambda c: x[c][x[c] > 0].sum() / max(1e-9, -x[c][x[c] <= 0].sum())  # noqa: E731
            print(f"R| {sym} {w}: {len(x)} tr | futures {x.fut.sum() * 100 / yrs:+.1f}%/yr PF {pf('fut'):.2f} || shares {x.sh.sum() * 100 / yrs:+.1f}%/yr PF {pf('sh'):.2f} "
                  f"win {(x.sh > 0).mean() * 100:.0f}% | shares minus futures {(x.sh - x.fut).mean() * 100:+.2f}% a trade", flush=True)
    by = R.assign(Y=R.d.dt.year).groupby("Y")[["fut", "sh"]].sum() * 100
    print(f"R| {sym} by year (shares / futures): {', '.join(f'{y} {r.sh:+.0f}/{r.fut:+.0f}' for y, r in by.sort_index(ascending=False).iterrows())}", flush=True)
A = pd.concat(ALL)
for w, a in W:
    x = A[A.d >= a]; yrs = (end - a).days / 365.25
    print(f"R| 4-stock basket {w}: {len(x)} tr | futures {x.fut.sum() * 100 / yrs / 4:+.1f}%/yr per sleeve || shares {x.sh.sum() * 100 / yrs / 4:+.1f}%/yr per sleeve "
          f"(average across the 4; each sleeve = the share bought with its full allocation each trade)", flush=True)
