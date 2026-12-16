"""Edge Scout 17 Dec 2026, P3b: completes P3's pre-registered neighbour check (multiplier one step above the train pick m4 = m5),
BTC + ETH only, same rules and costs as st4h_ema50.py."""
import os
import runpy

os.environ["ST_COINS"] = "BTCUSDT,ETHUSDT"
os.environ["ST_MULTS"] = "4,5"
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "st4h_ema50.py"), run_name="__main__")
