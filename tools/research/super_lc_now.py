"""Quick look: Member Direct long cups now (tools/super_md.py logic), printed as R| lines."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import super_md  # noqa: E402

super_md.main()
J = json.load(open(super_md.OUT))
for r in J["rows"]:
    if r.get("longcup") or r.get("longcup_near"):
        print(f"R| {r['code']} ({r['type']}, {r['name']}) close {r.get('close')} up30 {r.get('up30')} | breakout {r.get('longcup')} | forming {r.get('longcup_near')}", flush=True)
print("R| done", flush=True)
