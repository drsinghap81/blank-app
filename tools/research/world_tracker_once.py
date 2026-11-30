"""One-off (1 Dec 2026): build data/scan/world_tracker.json now (world-alerts builds it nightly from here on)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import world_sector_rrg as WS  # noqa: E402

WS.main("WORLDUSD")
import json  # noqa: E402
T = json.load(open("data/scan/world_tracker.json"))
print("R| world tracker", T["asof"], len(T["rows"]), {k: v["now"] for k, v in T["rows"].items()}, flush=True)
