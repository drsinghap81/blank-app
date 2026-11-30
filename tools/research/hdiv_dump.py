"""Dump ~9 months of daily OHLC for a few stocks as R| lines (30 Nov 2026: charts of hidden bullish divergence signals)."""
import pandas as pd
import yfinance as yf
SY = ["ICICIBANK", "EICHERMOT", "MARICO", "DIXON", "DRREDDY", "PIDILITIND"]
d = yf.download([s + ".NS" for s in SY], period="14mo", auto_adjust=True, progress=False, group_by="ticker")
for s in SY:
    x = d[s + ".NS"].dropna()
    for t, r in x.iterrows():
        print(f"R|{s},{t:%Y-%m-%d},{r.Open:.2f},{r.High:.2f},{r.Low:.2f},{r.Close:.2f}", flush=True)
