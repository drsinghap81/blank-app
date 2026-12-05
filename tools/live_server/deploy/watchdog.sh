#!/usr/bin/env bash
# Trend Desk watchdog (11 Nov 2026), run by systemd every minute as root (installed automatically by autoupdate.sh).
#  1. Health: GET http://127.0.0.1:8000/api/health with a 10 s limit. 3 failed checks in a row (about 3 minutes stuck or down),
#     or the server's background loop silent for over 10 minutes -> restart the app server. Your stops are GTTs on Angel, so a
#     restart never leaves a position unprotected; the Top Bottom bots run as their own services and are not touched.
#  2. Buttons in the app (Settings -> Server): the server writes var/cmd_update or var/cmd_restart; this script acts on it
#     within a minute (update = pull the latest code now, even in market hours, then restart).
APP=/opt/trenddesk; VAR=$APP/var; LOG=$VAR/watchdog.log; F=$VAR/wd_fail
log() { echo "$(date -u +%FT%TZ) $*" >> "$LOG"; tail -n 400 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"; }
for alt in $APP/repo/tools/live_server/var; do for c in cmd_update cmd_restart cmd_tbrestart; do [ -f "$alt/$c" ] && mv -f "$alt/$c" "$VAR/$c"; done; done   # if DATA_DIR isn't set
if [ -f "$VAR/cmd_update" ]; then rm -f "$VAR/cmd_update"; log "update requested from the app"; bash $APP/repo/tools/live_server/deploy/autoupdate.sh --now; echo 0 > "$F"; exit 0; fi
# 23 Nov 2026: restart the Top Bottom bots (app button) - only the ones running or due today; a fresh start re-checks Angel's positions
if [ -f "$VAR/cmd_tbrestart" ]; then rm -f "$VAR/cmd_tbrestart"; log "Top Bottom bot restart requested from the app"
  [ -f /etc/systemd/system/trenddesk-tb.service ] && systemctl restart trenddesk-tb && log "trenddesk-tb restarted"
  systemctl is-active -q trenddesk-tb-nifty && sleep 20 && systemctl restart trenddesk-tb-nifty && log "trenddesk-tb-nifty restarted"
  # 27 Nov 2026: one at a time, 20 s apart - restarting ~10 bots at once ran the 512 MB server out of memory and took the app down
  for u in $(systemctl list-units 'trenddesk-tbs@*.service' 'trenddesk-tbm@*.service' --state=active --no-legend --plain | awk '{print $1}'); do sleep 20; systemctl restart "$u" && log "$u restarted"; done; fi
# 24 Nov 2026: the app's "Install stock-futures bots" button (Top Bottom BEL / L&T / TMPV / TCS, buy only, Dry run)
for alt in $APP/repo/tools/live_server/var; do [ -f "$alt/cmd_tbstocks" ] && mv -f "$alt/cmd_tbstocks" "$VAR/cmd_tbstocks"; done
if [ -f "$VAR/cmd_tbstocks" ]; then rm -f "$VAR/cmd_tbstocks"; log "Top Bottom stock-futures bots: install requested from the app"
  bash $APP/repo/tools/live_server/deploy/tb_stocks_setup.sh >> "$LOG" 2>&1 && log "tb_stocks_setup.sh done" || log "tb_stocks_setup.sh failed (exit $?)"; fi
# 26 Nov 2026: the app's "Install MCX bots" button (Top Bottom CRUDEOILM / SILVERMIC / NATGASMINI / GOLDPETAL, Dry run)
for alt in $APP/repo/tools/live_server/var; do [ -f "$alt/cmd_tbmcx" ] && mv -f "$alt/cmd_tbmcx" "$VAR/cmd_tbmcx"; done
if [ -f "$VAR/cmd_tbmcx" ]; then rm -f "$VAR/cmd_tbmcx"; log "Top Bottom MCX bots: install requested from the app"
  bash $APP/repo/tools/live_server/deploy/tb_mcx_setup.sh >> "$LOG" 2>&1 && log "tb_mcx_setup.sh done" || log "tb_mcx_setup.sh failed (exit $?)"; fi
# 24 Nov 2026: Settings -> Server -> Connect moomoo (OpenD). The app writes cmd_opend.json (download link, moomoo ID, MD5 of the
# login password - never the password itself) and cmd_opendcode (the SMS code); this root script installs / answers, then deletes them.
for alt in $APP/repo/tools/live_server/var; do for c in cmd_opend.json cmd_opendcode; do [ -f "$alt/$c" ] && mv -f "$alt/$c" "$VAR/$c"; done; done
# (24 Nov 2026 fix) the install runs as its own systemd unit: a background job of this script was killed with the watchdog's cgroup.
# The password goes to $VAR/opend_pw.tmp (600, root) only for opend_login.py, which deletes it; a leftover is removed when no install runs.
if [ -f "$VAR/opend_pw.tmp" ] && ! systemctl is-active -q opend-install; then rm -f "$VAR/opend_pw.tmp"; fi
if [ -f "$VAR/cmd_opend.json" ] && systemctl is-active -q opend-install; then systemctl stop opend-install; sleep 2; log "previous OpenD install stopped for a new request"; fi
if [ -f "$VAR/cmd_opend.json" ] && ! systemctl is-active -q opend-install; then
  J="$VAR/cmd_opend.json"; U=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['url'])" "$J"); A=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['acc'])" "$J")
  P="$VAR/opend_pw.tmp"; ( umask 077; python3 -c "import json,sys;open(sys.argv[2],'w').write(json.load(open(sys.argv[1]))['pw'])" "$J" "$P" ); rm -f "$J"
  log "moomoo OpenD install requested from the app"
  echo "$(date -u +%FT%TZ) install started (download, memory, first login)..." > "$VAR/opend_install.txt"; chown trenddesk "$VAR/opend_install.txt" 2>/dev/null
  systemctl reset-failed opend-install 2>/dev/null || true
  systemd-run --unit=opend-install --collect --setenv=OPEND_ACC="$A" --setenv=OPEND_PWFILE="$P" \
    -p StandardOutput=append:"$VAR/opend_install.txt" -p StandardError=append:"$VAR/opend_install.txt" \
    bash $APP/repo/tools/live_server/deploy/opend_setup.sh "$U" >/dev/null 2>&1 || log "opend-install unit failed to start"
  unset A P
fi
# progress of the install unit for the app's log
if systemctl list-units --all --no-legend 'opend-install*' 2>/dev/null | grep -q . || [ -f "$VAR/opend_install.txt" ]; then
  { echo "install job: $(systemctl is-active opend-install 2>/dev/null) ($(date -u +%H:%M:%SZ))"; journalctl -u opend-install -n 8 --no-pager -o cat 2>/dev/null | grep -v '^$' | tail -n 8; } > "$VAR/opend_unit.txt" 2>&1
  chmod 644 "$VAR/opend_unit.txt"; fi
# the SMS code: while the first login runs, opend_login.py reads cmd_opendcode itself; otherwise pass it over OpenD's telnet port
if [ -f "$VAR/cmd_opendcode" ] && ! systemctl is-active -q opend-install; then C=$(tr -cd '0-9' < "$VAR/cmd_opendcode" | head -c 8); rm -f "$VAR/cmd_opendcode"
  [ -n "$C" ] && bash $APP/repo/tools/live_server/deploy/opend_setup.sh code "$C" > /dev/null 2>&1; log "moomoo SMS code passed to OpenD"; fi
if [ -f /etc/systemd/system/opend.service ]; then
  { echo "service: $(systemctl is-active opend)  checked: $(date -u +%FT%TZ)"; journalctl -u opend -n 25 --no-pager -o short-iso 2>&1 | tail -n 25; } > "$VAR/opend_status.txt" 2>&1
  [ -f /etc/trenddesk_opend_restarted ] || { systemctl is-active -q opend && systemctl restart trenddesk && touch /etc/trenddesk_opend_restarted; }
  chown trenddesk "$VAR/opend_status.txt" "$VAR/opend_setup.txt" 2>/dev/null; fi
chmod 644 "$VAR/opend_install.txt" "$VAR/opend_setup.txt" 2>/dev/null
if [ -f "$VAR/cmd_restart" ]; then rm -f "$VAR/cmd_restart"; log "restart requested from the app"; systemctl restart trenddesk; echo 0 > "$F"; exit 0; fi
# 19 Nov 2026: a 1 GB swap file (the server has ~400 MB of RAM; a restart that loads Angel's contract list could freeze it)
if [ -z "$(swapon --show --noheadings 2>/dev/null)" ] && [ ! -f "$VAR/swap_failed" ]; then
  if [ ! -f /swapfile ]; then
    { fallocate -l 1G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=1024; } >> "$LOG" 2>&1 && chmod 600 /swapfile && mkswap /swapfile >> "$LOG" 2>&1
  fi
  if swapon /swapfile >> "$LOG" 2>&1; then
    grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    sysctl -q vm.swappiness=10; log "swap file on (1 GB)"
  else
    touch "$VAR/swap_failed"; log "could not turn on the swap file"
  fi
fi
# 18 Nov 2026: Top Bottom (Bank Nifty) bot - the app's switch creates var/tb, but the bot service may never have been set up.
# Install it once (keeps the app's Live / auto-approve settings); on a weekday 08:25-15:20 IST start it once that day if it is not running.
TB=$VAR/tb
dow=$(TZ=Asia/Kolkata date +%u); hm=$(TZ=Asia/Kolkata date +%H%M); day=$(TZ=Asia/Kolkata date +%F)
if [ -d "$TB" ] && [ ! -f /etc/systemd/system/trenddesk-tb.timer ] && [ ! -f "$VAR/tb_setup_failed" ]; then
  log "Top Bottom bot not installed -> tb_setup.sh"
  bash $APP/repo/tools/live_server/deploy/tb_setup.sh >> "$LOG" 2>&1 || { touch "$VAR/tb_setup_failed"; log "tb_setup.sh failed (exit $?)"; }
fi
if [ -f /etc/systemd/system/trenddesk-tb.timer ] && [ "$dow" -le 5 ] && [ "$hm" -ge 0825 ] && [ "$hm" -lt 1520 ] \
   && [ "$(cat "$VAR/tb_started_day" 2>/dev/null)" != "$day" ] && ! systemctl is-active -q trenddesk-tb; then
  echo "$day" > "$VAR/tb_started_day"
  systemctl start trenddesk-tb && log "Top Bottom bot started for today" || log "Top Bottom bot start failed"
fi
# the bot's state for the app (Futures card -> Diagnostics)
{ if [ -f /etc/systemd/system/trenddesk-tb.timer ]; then
    echo "service: $(systemctl is-active trenddesk-tb)  timer: $(systemctl is-enabled trenddesk-tb.timer)  next: $(systemctl show trenddesk-tb.timer -p NextElapseUSecRealtime --value)  checked: $(date -u +%FT%TZ)"
    journalctl -u trenddesk-tb -n 30 --no-pager -o short-iso 2>&1 | tail -n 30
  else echo "service: not installed  checked: $(date -u +%FT%TZ)"; fi
  echo "--- setup / watchdog notes"; grep -n -A25 "Top Bottom\|tb_setup\|TB__SETUP" "$LOG" 2>/dev/null | grep -v "health\|restart" | tail -n 40
} > "$VAR/tb_diag.txt" 2>&1
chown trenddesk "$VAR/tb_diag.txt" 2>/dev/null
# 27 Nov 2026: each bot's own log for its card (every card showed the Bank Nifty bot's): tb_diag_<inst>.txt
for pair in "nifty:trenddesk-tb-nifty" $(for k in bnc belc ltc bel lt tmpv tcs; do echo "$k:trenddesk-tbs@$k"; done) $(for k in crude silver natgas gold; do echo "$k:trenddesk-tbm@$k"; done); do
  k=${pair%%:*}; u=${pair#*:}
  [ -f /etc/systemd/system/${u%@*}@.service ] || [ -f /etc/systemd/system/$u.service ] || continue
  { echo "service: $(systemctl is-active $u)  checked: $(date -u +%FT%TZ)"; journalctl -u $u -n 25 --no-pager -o short-iso 2>&1 | tail -n 25; } > "$VAR/tb_diag_$k.txt" 2>&1
  chown trenddesk "$VAR/tb_diag_$k.txt" 2>/dev/null
done
# 27 Nov 2026: after a reboot / crash the stock and MCX bots stayed down for the day (only Bank Nifty was started again). Start ONE
# missing bot per minute (memory: 512 MB) inside its session, once a day each: stocks 08:29-15:20 IST, MCX 08:31-23:00 IST.
if [ "$dow" -le 5 ]; then
  for pair in $(for k in bnc belc ltc; do echo "trenddesk-tbs@$k:0829:1520"; done) $(for k in crude silver natgas gold; do echo "trenddesk-tbm@$k:0831:2300"; done); do
    u=${pair%%:*}; r=${pair#*:}; a=${r%%:*}; b=${r#*:}
    systemctl is-enabled -q "${u%@*}@.service" 2>/dev/null || [ -f "/etc/systemd/system/${u%@*}@.service" ] || continue
    [ -d "$VAR/tb_${u#*@}" ] || continue
    if [ "$hm" -ge "$a" ] && [ "$hm" -lt "$b" ] && [ "$(cat "$VAR/tb_started_${u#*@}" 2>/dev/null)" != "$day" ] && ! systemctl is-active -q "$u"; then
      echo "$day" > "$VAR/tb_started_${u#*@}"
      systemctl start "$u" && log "$u started for today (was not running)" || log "$u start failed"
      break
    fi
  done
fi
H=$(curl -s -m 10 http://127.0.0.1:8000/api/health || true)
n=$(cat "$F" 2>/dev/null || echo 0)
if echo "$H" | grep -q '"ok":true'; then
  age=$(echo "$H" | python3 -c 'import sys,json; print(int(json.load(sys.stdin).get("loop_age") or 0))' 2>/dev/null || echo 0)
  if [ "$age" -gt 600 ]; then log "background loop silent for ${age}s -> restart"; systemctl restart trenddesk; echo 0 > "$F"; exit 0; fi
  echo 0 > "$F"; exit 0
fi
n=$((n + 1)); echo $n > "$F"; log "health check failed ($n in a row)"
if [ "$n" -ge 3 ]; then log "server stuck or down -> restart"; systemctl restart trenddesk; echo 0 > "$F"; fi
