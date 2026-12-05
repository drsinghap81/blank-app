#!/usr/bin/env bash
# 5 Dec 2026 (Amritpal: "If your backtest results are good on certain banks do it paper and live both"; "I need all live auto"):
# Top Bottom PROXY bots - the Bank Nifty futures signal (index rules 1/2/2, buffer 0.05%, gap 1%), traded in ONE LOT of a bank's
# near-month futures, both sides, rolled on expiry day like the Bank Nifty bot:
#   bns : Bank Nifty signal -> SBIN futures      (test 2016-26: +Rs 1.07 L/yr, worst run -Rs 0.96 L, 9 of 11 years up)
#   bna : Bank Nifty signal -> AXISBANK futures  (+Rs 0.82 L/yr, worst run -Rs 1.02 L, 9 of 11 years up)
# One at a time: a shared lock - Axis waits 5 s and trades only when SBI is not holding (SBI off / no margin / paused).
# A new position only when it fits the server's F&O room (SEBI cash half + your pledge budget; /opt/trenddesk/var/fo_room.json).
# They share the Bank Nifty bot's Angel session and the tbs@ units of tb_cash_setup.sh. They start in DRY RUN (paper);
# Auto > tick > Go live switches them to live + auto-approve.
# Installed once by deploy/autoupdate.sh, or:  sudo bash /opt/trenddesk/repo/tools/live_server/deploy/tb_proxy_setup.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
R=/opt/trenddesk/repo; V=/opt/trenddesk/venv; M=/opt/trenddesk/var/tb; VAR=/opt/trenddesk/var
[ -f /etc/systemd/system/trenddesk-tbs@.service ] || bash "$R/tools/live_server/deploy/tb_cash_setup.sh"
for row in "bns:SBIN:0" "bna:AXISBANK:5"; do
  IFS=: read -r k P W <<< "$row"; D=$VAR/tb_$k
  mkdir -p $D/app
  [ -f $D/config.json ] || cat > $D/config.json <<CFG
{
  "symbol": "BANKNIFTY",
  "proxy_symbol": "$P",
  "group_lock": "$M/proxy_bank.lock",
  "group_wait_s": $W,
  "fo_room_file": "$VAR/fo_room.json",
  "margin_pct": 25,
  "buffer_pts": 0,
  "buffer_pct": 0.05,
  "day_sl_pct": 1.0,
  "max_sl_pct": 2.0,
  "be_pct": 2.0,
  "gap_pct": 1.0,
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
echo "TB_PROXY__SETUP__DONE"
