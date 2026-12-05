#!/bin/bash
# 5 Dec 2026 (Amritpal: "Keep my strategies here only"): lock the server's /api/public/* links with a key.
# Makes a random key, saves it in the server's .env (no restart needed) and shows it ONCE so you can paste it into
# GitHub: repo drsinghap81/blank-app -> Settings -> Secrets and variables -> Actions -> New repository secret,
# name PUB_KEY. Until you run this, the links stay open as before.
# Run:  sudo bash /opt/trenddesk/repo/tools/live_server/deploy/pub_key.sh
set -e
F=/opt/trenddesk/.env
[ -f "$F" ] || { echo "no $F"; exit 1; }
K=$(openssl rand -hex 24)
sed -i '/^PUB_KEY=/d' "$F"
printf "PUB_KEY='%s'\n" "$K" >> "$F"
chown trenddesk "$F" 2>/dev/null || true; chmod 600 "$F"
echo
echo "Saved on the server. Copy this key into GitHub as the secret PUB_KEY (it is not shown again):"
echo
echo "  $K"
echo
unset K
C=$(curl -s -o /dev/null -w "%{http_code}" https://13-126-118-48.sslip.io/api/public/crypto_sq || true)
echo "Check: the ETH squeeze link without the key now answers $C (403 = locked)."
