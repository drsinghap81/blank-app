#!/bin/bash
# 29 Nov 2026: check the saved CoinDCX key with CoinDCX (read-only: lists futures positions) - no keys typed.
# Run:  sudo bash /opt/trenddesk/repo/tools/live_server/deploy/coindcx_check.sh
cd /opt/trenddesk/repo/tools/live_server
sudo -u trenddesk /opt/trenddesk/venv/bin/python - <<'PY' || true
import requests, crypto_tb
print("server IP seen by the internet (IPv4 forced):", requests.get("https://api.ipify.org", timeout=10).text)
d = crypto_tb.DCX()
try:
    p = d.positions(); print("CoinDCX accepted the key. Open futures positions:", sum(1 for x in p if float(x.get("active_pos") or 0) != 0))
except Exception as e:
    print("CoinDCX did not accept the key:", str(e)[:200])
PY
