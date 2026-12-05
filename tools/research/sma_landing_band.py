"""5 Dec 2026 (Amritpal: "Keep a 20 sma low high band"): landing on the 20 SMA of highs / lows band vs the 20 SMA line (wrapper)."""
import os, runpy
os.environ["BAND"] = "1"
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sma_landing_periods.py"), run_name="__main__")
