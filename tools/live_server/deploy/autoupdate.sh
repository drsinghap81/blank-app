#!/usr/bin/env bash
# Trend Desk server: smarter auto-update (replaces the once-a-day 08:00 IST cron).
#   Every 15 minutes: fetch GitHub; if there is new code AND it is outside Indian market hours (weekdays 09:00-15:35 IST),
#   pull it, install any new Python packages, and restart the app server. During the session nothing restarts: the update
#   waits for the close. The Top Bottom bots are not restarted; they use the new code from their next morning start.
# Install once:   sudo bash /opt/trenddesk/repo/tools/live_server/deploy/autoupdate.sh --install
set -uo pipefail
APP=/opt/trenddesk; R=$APP/repo; V=$APP/venv; LOG=$APP/var/autoupdate.log
if [ "${1:-}" = "--install" ]; then
  [ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
  rm -f /etc/cron.d/trenddesk-update
  cat > /etc/systemd/system/trenddesk-autoupdate.service <<UNIT
[Unit]
Description=Trend Desk auto-update (new code outside Indian market hours)
[Service]
Type=oneshot
ExecStart=/bin/bash $R/tools/live_server/deploy/autoupdate.sh
UNIT
  cat > /etc/systemd/system/trenddesk-autoupdate.timer <<UNIT
[Unit]
Description=Check for Trend Desk updates every 15 minutes
[Timer]
OnBootSec=2min
OnUnitActiveSec=15min
Persistent=true
[Install]
WantedBy=timers.target
UNIT
  systemctl daemon-reload && systemctl enable --now trenddesk-autoupdate.timer >/dev/null
  git -C "$R" fetch -q origin main && git -C "$R" merge -q --ff-only origin/main
  $V/bin/pip install -q -r "$R/tools/live_server/requirements.txt" >/dev/null 2>&1
  [ -f "$R/tools/angel/requirements.txt" ] && $V/bin/pip install -q -r "$R/tools/angel/requirements.txt" >/dev/null 2>&1
  systemctl restart trenddesk
  echo "AUTOUPDATE__INSTALLED  next checks: every 15 min ($(systemctl is-active trenddesk-autoupdate.timer))"; exit 0
fi
mkdir -p "$(dirname "$LOG")"
log() { echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }
# 24 Nov 2026: the moomoo SDK writes its logs under the app user's home; without /home/trenddesk every moomoo call failed
if [ "$(id -u)" = 0 ] && id trenddesk >/dev/null 2>&1 && [ ! -d /home/trenddesk ]; then mkdir -p /home/trenddesk && chown trenddesk: /home/trenddesk; fi
# 11 Nov 2026: install the watchdog (every minute) once, automatically
if [ "$(id -u)" = 0 ] && [ ! -f /etc/systemd/system/trenddesk-watchdog.timer ]; then
  cat > /etc/systemd/system/trenddesk-watchdog.service <<UNIT
[Unit]
Description=Trend Desk watchdog (restart a stuck server; app Update / Restart buttons)
[Service]
Type=oneshot
ExecStart=/bin/bash $R/tools/live_server/deploy/watchdog.sh
UNIT
  cat > /etc/systemd/system/trenddesk-watchdog.timer <<UNIT
[Unit]
Description=Trend Desk watchdog every minute
[Timer]
OnBootSec=1min
OnUnitActiveSec=1min
AccuracySec=5s
[Install]
WantedBy=timers.target
UNIT
  systemctl daemon-reload && systemctl enable --now trenddesk-watchdog.timer >/dev/null && log "watchdog installed"
fi
# 5 Dec 2026 (Amritpal: "Drop nifty from top bottom", then "keep only those bits that I can trade live"): retire the Nifty bot and the
# 4 stock-FUTURES sleeves (BEL, L&T -> cash bots; TMPV, TCS dropped) - each timer is switched off only once its bot holds no position
# (live or dry run); while one is open the bot keeps running so its own exits close it. Logged once per bot.
if [ "$(id -u)" = 0 ]; then
  for pair in "nifty:trenddesk-tb-nifty" "bel:trenddesk-tbs@bel" "lt:trenddesk-tbs@lt" "tmpv:trenddesk-tbs@tmpv" "tcs:trenddesk-tbs@tcs"; do
    k=${pair%%:*}; u=${pair#*:}
    systemctl is-enabled "$u.timer" >/dev/null 2>&1 || continue
    NP=$($V/bin/python - "$k" <<'PY' 2>/dev/null
import json, sys
n = 0
for f in ("state.json", "state_dry.json"):
    try:
        n += abs(int(json.load(open(f"/opt/trenddesk/var/tb_{sys.argv[1]}/{f}")).get("pos") or 0))
    except Exception:
        pass
print(n)
PY
)
    if [ "${NP:-1}" = "0" ]; then
      systemctl disable --now "$u.timer" >/dev/null 2>&1; systemctl stop "$u.service" >/dev/null 2>&1
      log "Top Bottom $k retired: timer disabled (no position open)"
    elif [ ! -f $APP/var/tb_$k/.retire_wait ]; then
      touch $APP/var/tb_$k/.retire_wait; log "Top Bottom $k retire waiting: a position is open - it closes on its own exit first"
    fi
  done
  # the cash bots (BANKBEES / BEL / L&T shares, Dry run) - installed once, after the code that knows them has been pulled
  cdow=$(TZ=Asia/Kolkata date +%u); chm=$(TZ=Asia/Kolkata date +%H%M)
  if [ ! -d $APP/var/tb_bnc ] && [ -f /etc/systemd/system/trenddesk-tb.service ] && grep -q cash_symbol "$R/tools/angel/angel_broker.py" 2>/dev/null \
     && { [ "$cdow" -gt 5 ] || [ "$chm" -lt 0815 ] || [ "$chm" -ge 1545 ]; }; then      # never during market hours (no Angel log-in clash)
    bash "$R/tools/live_server/deploy/tb_cash_setup.sh" >> "$LOG" 2>&1 && log "Top Bottom cash bots installed (Dry run)" || log "tb_cash_setup.sh failed"
  fi
  # 5 Dec 2026: the proxy bots (Bank Nifty signal -> SBI / Axis futures, Dry run) - same rules
  if [ ! -d $APP/var/tb_bns ] && [ -f /etc/systemd/system/trenddesk-tb.service ] && grep -q proxy_symbol "$R/tools/angel/angel_broker.py" 2>/dev/null \
     && { [ "$cdow" -gt 5 ] || [ "$chm" -lt 0815 ] || [ "$chm" -ge 1545 ]; }; then
    bash "$R/tools/live_server/deploy/tb_proxy_setup.sh" >> "$LOG" 2>&1 && log "Top Bottom proxy bots installed (Dry run)" || log "tb_proxy_setup.sh failed"
  fi
fi
status() { echo "{\"waiting\": $1, \"version\": \"$(git -C "$R" rev-parse --short HEAD)\", \"latest\": \"$(git -C "$R" rev-parse --short origin/main 2>/dev/null)\", \"at\": \"$(date -u +%FT%TZ)\"}" > $APP/var/update_status.json; chown trenddesk $APP/var/update_status.json 2>/dev/null; }
git -C "$R" fetch -q origin main || { log "fetch failed"; exit 0; }
[ "$(git -C "$R" rev-parse HEAD)" = "$(git -C "$R" rev-parse origin/main)" ] && { status false; exit 0; }
if [ "${1:-}" != "--now" ]; then
  dow=$(TZ=Asia/Kolkata date +%u); hm=$(TZ=Asia/Kolkata date +%H%M)
  if [ "$dow" -le 5 ] && [ "$hm" -ge 0900 ] && [ "$hm" -lt 1535 ]; then log "new code waiting for the close"; status true; exit 0; fi
fi
old=$(git -C "$R" rev-parse --short HEAD)
git -C "$R" merge -q --ff-only origin/main || { log "pull failed"; exit 0; }
$V/bin/pip install -q -r "$R/tools/live_server/requirements.txt" >/dev/null 2>&1 || log "pip (server) failed"
[ -f "$R/tools/angel/requirements.txt" ] && { $V/bin/pip install -q -r "$R/tools/angel/requirements.txt" >/dev/null 2>&1 || log "pip (bot) failed"; }
systemctl restart trenddesk && log "updated $old -> $(git -C "$R" rev-parse --short HEAD), server restarted" || log "restart failed"
status false
