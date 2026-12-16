"""16 Dec 2026 (Amritpal: "There must be stocks with highly liquid options"): print the option trader's measured spreads per underlying
(server /api/public/opt_spread: every 5 minutes, last 10 days - median / quartile spread as % of premium, median premium, how often the
live liquidity check passed and why it failed). Market quotes only."""
import json
import os
import sys

import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from pub_hdr import headers  # noqa: E402

r = requests.get("https://13-126-118-48.sslip.io/api/public/opt_spread", headers=headers(), timeout=60)
print("R| HTTP", r.status_code, flush=True)
for x in (r.json().get("rows") or []):
    print("R|", json.dumps(x), flush=True)
