"""10 Dec 2026: wrapper - tb_crypto_close.py with SWING_ONLY: minimum turn depth 0 / 0.5 / 1 / 2 / 3% for the crypto Top Bottom bot,
entry-day stop live all day (exact order from 5m bars) or checked on the close with exit at the close."""
import os, runpy
os.environ["SWING_ONLY"] = "1"
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tb_crypto_close.py"), run_name="__main__")
