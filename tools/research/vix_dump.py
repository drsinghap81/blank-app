"""Dump India VIX daily closes (Yahoo ^INDIAVIX) 2015+ as R| lines: date,close;... (4 Dec 2026, VIX>25 kill-switch test)."""
import yfinance as yf
d = yf.download("^INDIAVIX", start="2015-06-01", progress=False, auto_adjust=False)
d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]
c = d.Close.dropna()
rows = [f"{i:%Y-%m-%d},{v:.2f}" for i, v in c.items()]
for k in range(0, len(rows), 200):
    print("R|" + ";".join(rows[k:k + 200]), flush=True)
