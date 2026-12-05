#!/usr/bin/env bash
# 5 Dec 2026 (Amritpal: Top Bottom at 0.25% risk, "keep only those bits that I can trade live"): Top Bottom CASH bots, BUY ONLY.
# Each watches its futures (the tested signal) and trades the NSE cash instrument, delivery, sized so the 2% / 3% max stop loses
# Rs 5,000 (0.25% of Rs 20 L), at most Rs 3 L a trade:
#   bnc  : Bank Nifty futures -> BANKBEES   (index rules 1/2/2)  - actual-ETF test since 2021 +8.8%/yr per sleeve
#   belc : BEL futures       -> BEL shares (stock rules 1.5/3/3)  - actual-share test since 2021 +22%/yr per sleeve
#   ltc  : L&T futures       -> LT shares  (stock rules 1.5/3/3)  - +11%/yr since 2021
# They share the Bank Nifty bot's Angel session, start in DRY RUN and ask your OK for every level (auto-approve in the app).
# Installed once by deploy/autoupdate.sh, or:  sudo bash /opt/trenddesk/repo/tools/live_server/deploy/tb_cash_setup.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
R=/opt/trenddesk/repo; V=/opt/trenddesk/venv; M=/opt/trenddesk/var/tb
[ -f /etc/systemd/system/trenddesk-tb.service ] || { echo "install the Bank Nifty bot first (tb_setup.sh)"; exit 1; }
grep -q TB_SESSION_OUT /etc/systemd/system/trenddesk-tb.service || \
  sed -i 's|^Environment=TB_STATE_DIR=/opt/trenddesk/var/tb |Environment=TB_SESSION_OUT=/opt/trenddesk/var/tb/session.json TB_STATE_DIR=/opt/trenddesk/var/tb |' /etc/systemd/system/trenddesk-tb.service
cat > /etc/systemd/system/trenddesk-tbs@.service <<'UNIT'
[Unit]
Description=Top Bottom bot %i, buy only (one trading day; shares the Bank Nifty bot's Angel session)
After=network-online.target trenddesk.service trenddesk-tb.service
Wants=network-online.target

[Service]
Type=simple
User=trenddesk
WorkingDirectory=/opt/trenddesk/var/tb_%i
EnvironmentFile=/opt/trenddesk/.env
Environment=TB_STATE_DIR=/opt/trenddesk/var/tb_%i TB_CHANNEL=app TB_CONFIG=/opt/trenddesk/var/tb_%i/config.json TB_SESSION_FROM=/opt/trenddesk/var/tb/session.json
ExecStart=/opt/trenddesk/venv/bin/python /opt/trenddesk/repo/tools/angel/run_bot.py --no-pull
Restart=on-failure
RestartSec=60
TimeoutStopSec=90
UNIT
cat > /etc/systemd/system/trenddesk-tbs@.timer <<'UNIT'
[Unit]
Description=Start the Top Bottom bot %i on weekday mornings (08:29 IST, after the Bank Nifty bot logs in)

[Timer]
OnCalendar=Mon..Fri 08:29 Asia/Kolkata
RandomizedDelaySec=60
Persistent=false
Unit=trenddesk-tbs@%i.service

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
for row in "bnc:BANKNIFTY:BANKBEES:1.0:2.0:2.0:1.0" "belc:BEL:BEL:1.5:3.0:3.0:1.5" "ltc:LT:LT:1.5:3.0:3.0:1.5"; do
  IFS=: read -r k S C D1 MX BE GP <<< "$row"; D=/opt/trenddesk/var/tb_$k
  mkdir -p $D/app
  [ -f $D/config.json ] || cat > $D/config.json <<CFG
{
  "symbol": "$S",
  "cash_symbol": "$C",
  "risk_rs": 5000,
  "cash_max_rs": 300000,
  "long_only": true,
  "buffer_pts": 0,
  "buffer_pct": 0.05,
  "day_sl_pct": $D1,
  "max_sl_pct": $MX,
  "be_pct": $BE,
  "gap_pct": $GP,
  "event_exit": false,
  "lots": 1,
  "max_lots": 1,
  "channel": "app",
  "confirm_entries": true,
  "confirm_reversals": true,
  "no_reply": "skip",
  "login_mode": "onetap",
  "morning_button": false,
  "max_daily_loss_rs": 0,
  "max_entries_per_day": 2,
  "heartbeat_minutes": 0
}
CFG
  [ -f $D/mode.json ] || echo '{"live": false}' > $D/mode.json
  chown -R trenddesk $D
  systemctl enable --now trenddesk-tbs@$k.timer >/dev/null
  (cd $D && sudo -u trenddesk env $(grep -v '^#' /opt/trenddesk/.env | grep '=' | sed 's/[[:space:]]#.*$//' | xargs -d '\n') \
    TB_STATE_DIR=$D TB_CHANNEL=app TB_CONFIG=$D/config.json TB_SESSION_FROM=$M/session.json $V/bin/python $R/tools/angel/run_bot.py --init --check --no-pull 2>&1 | tail -n 4) \
    || echo "$k: init check failed (it retries at the next morning start)"
done
echo "TB_CASH__SETUP__DONE"
