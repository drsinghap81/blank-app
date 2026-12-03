"""Weekly RSI(14) now (this week so far) vs the last completed week, for the RSI gate indices (3 Dec 2026: "has RSI crossed 60 now").
Same formula as tools/trade_plan.py (Wilder, weekly Friday closes). Yahoo, ~1 minute delayed. Prints R| lines."""
import pandas as pd
import yfinance as yf

IX = {"NIFTY INFRASTRUCTURE": "^CNXINFRA", "NIFTY 500": "^CRSLDX", "NIFTY 50": "^NSEI", "NIFTY MIDCAP 150": "NIFTYMIDCAP150.NS"}
for k, t in IX.items():
    try:
        d = yf.download(t, period="3y", interval="1d", auto_adjust=False, progress=False)["Close"].squeeze().dropna()
        w = d.resample("W-FRI").last(); dl = w.diff()
        up = dl.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean(); dn = (-dl.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
        r = 100 - 100 / (1 + up / dn)
        print(f"R| {k}: last {d.index[-1].date()} close {d.iloc[-1]:.2f} | weekly RSI this week so far {r.iloc[-1]:.1f} | last completed week {r.iloc[-2]:.1f} ({r.index[-2].date()})", flush=True)
    except Exception as e:  # noqa: BLE001
        print("R|", k, "failed", e)
