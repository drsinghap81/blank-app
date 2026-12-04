"""5 Dec 2026: latest ETH 5-minute squeeze setups with the BB walk + squeeze-expanding filter (wrapper for crypto_sma_last.py)."""
import os, runpy
os.environ["TF"] = "5min"; os.environ["BB"] = "both"
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_last.py"), run_name="__main__")
