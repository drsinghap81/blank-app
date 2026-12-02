"""Monthly OHLC + the system trades for a few inverse ETFs, for charting (2 Dec 2026, Amritpal: "show me a monthly ath chart of the past")."""
import os, sys
import pandas as pd
import yfinance as yf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import tf921_long_base_test as TL  # noqa: E402
TL.KEEP_OPEN = True; TL.MINV, TL.COST = 0, 0.004
for k in ["SH", "PSQ", "QID", "DXD"]:
    x = yf.download(k, period="max", auto_adjust=True, progress=False)
    x.columns = [c[0] if isinstance(c, tuple) else c for c in x.columns]
    x = x.rename(columns={"Open": "O", "High": "H", "Low": "L", "Close": "C", "Volume": "V"}).dropna(subset=["C"])
    m = x.resample("ME").agg({"O": "first", "H": "max", "L": "min", "C": "last"}).dropna()
    print("R|M " + k + " " + ";".join(f"{d:%Y-%m},{r.O:.3f},{r.H:.3f},{r.L:.3f},{r.C:.3f}" for d, r in m.iterrows()), flush=True)
    for t in TL.trades_for(k, x, {}, "live"):
        if (t["sys"] == "tf" and t["v"] == "B") or (t["sys"] == "mom" and t["v"] == "C"):
            print(f"R|T {k} {t['sys']} {t['d'].date()} {t['e']:.3f} {t['dx'].date()} {t['x']:.3f} base {t['base']}", flush=True)
