"""Quick look: Member Direct long cups now (tools/super_md.py logic), printed as R| lines."""
import json
import pandas as pd
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import super_md  # noqa: E402

super_md.main()
J = json.load(open(super_md.OUT))
for r in J["rows"]:
    if r.get("longcup") or r.get("longcup_near"):
        print(f"R| {r['code']} ({r['type']}, {r['name']}) close {r.get('close')} up30 {r.get('up30')} | breakout {r.get('longcup')} | forming {r.get('longcup_near')}", flush=True)
print("R| done", flush=True)
import yfinance as yf  # noqa: E402
for code in ("ANN", "FPR", "DDR"):
    for adj in (False, True):
        d = yf.download(code + ".AX", start="2000-01-01", auto_adjust=adj, progress=False)
        d.columns = [x[0] if isinstance(x, tuple) else x for x in d.columns]
        m = d.High.resample("ME").max(); top = m[m.index < "2026-08-01"].sort_values(ascending=False).head(3)
        print(f"R| {code} {'div-adjusted' if adj else 'TradingView (split only)'}: highest monthly highs before Aug 2026: "
              + ", ".join(f"{i:%Y-%m} {v:.2f}" for i, v in top.items()) + f" | Aug-2026 close {d.Close.resample('ME').last().get(pd.Timestamp('2026-08-31'), float('nan')):.2f} | now {d.Close.iloc[-1]:.2f}", flush=True)
