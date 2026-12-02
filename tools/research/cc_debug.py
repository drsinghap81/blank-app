"""debug: daily HOLD sim vs Yahoo buy-and-hold per stock"""
import numpy as np, pandas as pd, yfinance as yf
import covered_call_adjust_test as M
D = M.load()
Y = yf.download([n + ".NS" for n in M.NAMES if n != "TATAMOTORS"] + ["TMPV.NS"], start="2010-01-01", auto_adjust=True, progress=False)["Close"]
Y.columns = [c.replace(".NS", "") for c in Y.columns]; Y["TATAMOTORS"] = Y["TMPV"]
for nm in ["KOTAKBANK", "RELIANCE", "SBIN"]:
    g = D[D.SYMBOL == nm]; y = Y[nm].dropna()
    r, _ = M.sim(nm, g, y, "HOLD")
    eq = (1 + r).cumprod()
    a, b = r.index[0], r.index[-1]
    print(f"R| {nm}: sim {eq.iloc[-1]:.2f}x vs yahoo {y.asof(b) / y.asof(a):.2f}x  {a.date()}..{b.date()} days {len(r)}", flush=True)
    big = r[r.abs() > 0.08]
    print(f"R|   big days: " + ", ".join(f"{d.date()} {v * 100:+.0f}%" for d, v in big.items()), flush=True)
    yy = y[(y.index >= a)]; yb = yy.pct_change()[yy.pct_change().abs() > 0.08]
    print(f"R|   yahoo big days: " + ", ".join(f"{d.date()} {v * 100:+.0f}%" for d, v in yb.items()), flush=True)
    f = g[g.INST == "FUT"].sort_values(["Date", "EXPIRY"]).groupby("Date").first().CLOSE
    fb = f.pct_change()[f.pct_change().abs() > 0.08]
    print(f"R|   futures big days: " + ", ".join(f"{d.date()} {v * 100:+.0f}%" for d, v in fb.items()), flush=True)
