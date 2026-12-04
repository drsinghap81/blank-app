"""5 Dec 2026 (Amritpal: "bot would have missed this too as 20 and 200 sma are about 0.5% apart"): the closeness limit 0.20% (live) vs
0.25 / 0.30 / 0.40 / 0.50%, everything else as live (wrapper for crypto_sma_flat.py)."""
import os, runpy
os.environ["NEAR"] = "0.002,0.0025,0.003,0.004,0.005"
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_flat.py"), run_name="__main__")
