"""Wrapper: crypto_sma_squeeze.py with the 'enter near, take profits away' exit (MODE=wide) - 5 Dec 2026."""
import os, runpy
os.environ["MODE"] = "wide"
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="__main__")
