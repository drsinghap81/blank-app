"""Wrapper: range_breakout_retest on crypto (12 Dec 2026)."""
import os
import runpy
os.environ["RBR_MK"] = "CRYPTO"
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "range_breakout_retest.py"), run_name="__main__")
