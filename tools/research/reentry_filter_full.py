"""Full-history run of reentry_filter_test (1 Dec 2026): last 2y, 2023+, 2017+."""
import os
import sys

os.environ["FULL"] = "1"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reentry_filter_test as T  # noqa: E402

T.main()
