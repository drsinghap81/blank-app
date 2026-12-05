"""5 Dec 2026 (Amritpal: "There must be a way to mimic futures movement" at a fraction of a Bank Nifty lot). The smallest liquid futures
that move with Bank Nifty are its big constituents: HDFC Bank (lot 650 x ~Rs 870 = ~Rs 5.7 L = 0.29 BN lot), SBI, Axis, Kotak.
Signals: the live Top Bottom engine on BN futures (both sides, as tools/research/tb_bn_options.py). Each trade is executed in the stock
future at the moment BN hits the level: stock price = stock's previous close x (BN fill / BN previous close); same at the exit.
Also each stock's OWN Top Bottom signals (stock rules: day stop 1.5%, max 3%, breakeven 3%). Lot = today's lot, costs 0.05% a side.
Trades spanning a stock data jump (> 15% in a day: splits / bonus) are dropped. R| lines per variant."""
import os, sys
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
import topbottom_backtest as tbb  # noqa: E402
D = os.path.join(HERE, "..", "..", "data", "futures")


def load(s):
    x = pd.read_csv(os.path.join(D, s + ".csv"), parse_dates=["Date"]).set_index("Date")
    lot = float(x.Lot.dropna().iloc[-1]) if "Lot" in x and x.Lot.notna().any() else 1.0
    x = x[["Open", "High", "Low", "Close"]].dropna(); x = x[(x.High >= x.Low) & (x.index >= "2015-06-01")]
    return x, lot


bn, bnlot = load("BANKNIFTY")
TB = tbb.run_live(bn, tbb.Params(mode="live", buffer_pct=0.05, day_sl_pct=1.0, max_sl_pct=2.0, be_pct=2.0, gap_pct=1.0))
TB = TB[pd.to_datetime(TB.EntryDate) >= "2016-01-01"]
end = bn.index[-1]


def report(lab, D_, ref_lot):
    if not len(D_):
        print(f"R| {lab}: none", flush=True); return
    D_ = D_.sort_values("d"); eq = D_.pnl.cumsum(); dd = (eq - eq.cummax().clip(lower=0)).min(); yrs = (end - D_.d.min()).days / 365.25
    by = D_.groupby(D_.d.dt.year).pnl.sum(); w = lambda days: D_[D_.d >= end - pd.Timedelta(days=days)].pnl.sum()  # noqa: E731
    print(f"R| {lab} (lot value ~Rs {ref_lot / 1e5:.1f} L): {len(D_)} trades, won {(D_.pnl > 0).mean() * 100:.0f}%, avg Rs {D_.pnl.mean():+,.0f}, worst Rs {D_.pnl.min():+,.0f}, "
          f"Rs {D_.pnl.sum() / yrs:+,.0f}/yr, worst run Rs {dd:,.0f}, last 3y Rs {w(1095):+,.0f}, last 1y Rs {w(365):+,.0f}", flush=True)
    print(f"R| {lab} by year: " + ", ".join(f"{y} {v / 1000:+.0f}k" for y, v in sorted(by.items(), reverse=True)), flush=True)


rows = []
for _, t in TB.iterrows():
    sd = 1 if t.Side == "BUY" else -1; rows.append(dict(d=pd.Timestamp(t.EntryDate), pnl=sd * (t.Exit - t.Entry) * bnlot - 0.0005 * (t.Entry + t.Exit) * bnlot))
report("BN futures, 1 lot", pd.DataFrame(rows), float(bn.Close.iloc[-1]) * bnlot)
for s in ("HDFCBANK", "SBIN", "AXISBANK", "KOTAKBANK", "ICICIBANK"):
    x, lot = load(s); jump = x.Close.pct_change().abs() > 0.15; bad = list(x.index[jump])
    bc, sc = bn.Close, x.Close.reindex(bn.index).ffill()
    rows = []
    for _, t in TB.iterrows():
        a, b = pd.Timestamp(t.EntryDate), pd.Timestamp(t.ExitDate) if pd.notna(t.ExitDate) else end
        if a not in bc.index or b not in bc.index or any(a < g <= b for g in bad):
            continue
        ia, ib = bc.index.get_loc(a), bc.index.get_loc(b)
        if ia == 0 or ib == 0:
            continue
        pin = sc.iloc[ia - 1] * t.Entry / bc.iloc[ia - 1]; pout = sc.iloc[ib - 1] * t.Exit / bc.iloc[ib - 1]
        sd = 1 if t.Side == "BUY" else -1
        rows.append(dict(d=a, pnl=sd * (pout - pin) * lot - 0.0005 * (pin + pout) * lot))
    report(f"{s} futures on the BN signal", pd.DataFrame(rows), float(x.Close.iloc[-1]) * lot)
    own = tbb.run_live(x, tbb.Params.for_stocks(mode="live", buffer_pct=0.05, gap_pct=1.0))
    own = own[pd.to_datetime(own.EntryDate) >= "2016-01-01"]
    rows = []
    for _, t in own.iterrows():
        a, b = pd.Timestamp(t.EntryDate), pd.Timestamp(t.ExitDate) if pd.notna(t.ExitDate) else end
        if any(a < g <= b for g in bad):
            continue
        sd = 1 if t.Side == "BUY" else -1
        rows.append(dict(d=a, pnl=sd * (t.Exit - t.Entry) * lot - 0.0005 * (t.Entry + t.Exit) * lot))
    report(f"{s} futures on its OWN Top Bottom", pd.DataFrame(rows), float(x.Close.iloc[-1]) * lot)
