"""Headers for the Trend Desk server's /api/public/* links (5 Dec 2026, Amritpal: "Keep my strategies here only").
Inside a GitHub Actions job with `permissions: id-token: write`, asks GitHub for a short-lived signed token (audience
"trenddesk") that the server checks; no stored secret. A PUB_KEY env var (deploy/pub_key.sh) also works."""
import os

import requests


def headers():
    h = {}
    if os.environ.get("PUB_KEY"):
        h["X-Pub-Key"] = os.environ["PUB_KEY"]
    u, t = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"), os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if u and t:
        try:
            v = requests.get(u + "&audience=trenddesk", headers={"Authorization": "bearer " + t}, timeout=20).json()["value"]
            h["Authorization"] = "Bearer " + v
        except Exception:  # noqa: BLE001
            pass
    return h
