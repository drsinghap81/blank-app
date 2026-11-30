"""Full-history run of stock_green_entry_test (1 Dec 2026, Amritpal: "yes proceed"): entries 2017 -> now, newest periods first."""
import os
import sys

os.environ["START"] = "2017-01-01"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stock_green_entry_test as T  # noqa: E402

T.START = T.pd.Timestamp("2017-01-01")
T.main()
