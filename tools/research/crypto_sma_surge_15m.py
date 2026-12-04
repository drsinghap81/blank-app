"""Wrapper: crypto_sma_squeeze.py on 15min candles, both exits (1:2/1:3 and wide-apart) - 5 Dec 2026."""
import os, runpy
p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py")
os.environ["TF"] = "15min"
for m in ("rr", "wide"):
    os.environ["MODE"] = m
    runpy.run_path(p, run_name="__main__")
