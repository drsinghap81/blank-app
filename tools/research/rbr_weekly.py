"""Wrapper: range_breakout_retest on UNIV='NSE'; os.environ['TF']='W' (12 Dec 2026)."""
import os
import runpy
os.environ["UNIV"] = 'NSE'
os.environ['TF'] = 'W'
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "range_breakout_retest.py"), run_name="__main__")
