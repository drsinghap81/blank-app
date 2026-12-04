"""Condor setup check now (4 Dec 2026): for Indian indices, the tested 'pause after a big move' filter
(|10-day move| >= 3.5% Nifty / 4.5% Bank Nifty, last 3 days' high-low range < 2%) plus realized vol (10 / 20 / 60 day, annualized)
to compare with option IV. Prints R| lines."""
import numpy as np, pandas as pd, yfinance as yf
for t, nm in (("^NSEI", "NIFTY"), ("^NSEBANK", "BANKNIFTY"), ("^BSESN", "SENSEX"), ("NIFTY_FIN_SERVICE.NS", "FINNIFTY"), ("NIFTY_MID_SELECT.NS", "MIDCPNIFTY"), ("^NSEMDCP50", "MIDCAP50")):
    try:
        d = yf.download(t, period="1y", progress=False, auto_adjust=False)
        d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]; d = d.dropna()
        c = d.Close; r = np.log(c).diff()
        mv10 = (c.iloc[-1] / c.iloc[-11] - 1) * 100; rng3 = (d.High.iloc[-3:].max() / d.Low.iloc[-3:].min() - 1) * 100
        rv = {n: r.iloc[-n:].std() * np.sqrt(252) * 100 for n in (10, 20, 60)}
        # how often the 'big move + pause' fired in the last year, and the 5 most recent closes
        mv = (c / c.shift(10) - 1).abs() * 100; rg = (d.High.rolling(3).max() / d.Low.rolling(3).min() - 1) * 100
        print(f"R| {nm}: last {d.index[-1]:%d %b} close {c.iloc[-1]:,.0f} | 10-day move {mv10:+.1f}% | 3-day range {rng3:.1f}% | realized vol 10d {rv[10]:.1f}% 20d {rv[20]:.1f}% 60d {rv[60]:.1f}% "
              f"| filter days last 1y (move>=3.5, range<2): {int(((mv >= 3.5) & (rg < 2)).sum())} | last 5 closes {', '.join(f'{v:,.0f}' for v in c.iloc[-5:])}", flush=True)
    except Exception as ex:  # noqa: BLE001
        print(f"R| {nm}: error {str(ex)[:80]}", flush=True)
