"""Run the Top Bottom bot for one trading day on Angel One.

Start it any time before 09:00 IST (14:30 Melbourne in summer / 13:30 in winter).
It waits for the open, trades until the close, records the day's bar and exits.

    python tools/angel/run_bot.py            # normal day
    python tools/angel/run_bot.py --check    # login + show today's plan, no trading
    python tools/angel/run_bot.py --init     # (re)start FLAT from today, waiting for fresh levels

Cloud mode (deploy/setup.sh): a timer starts this at 08:30 IST on weekdays. It sends a Telegram message with
▶️ Start / ⏸️ Skip buttons. Nothing trades unless you tap Start (an open position is still managed in one-tap mode).
login_mode "onetap": the server holds the TOTP secret and logs in by itself after you tap Start.
login_mode "code"  : after Start, reply with the 6-digit code from your authenticator (secret never stored).

Settings: tools/angel/config.json (copy config.example.json)
Secrets : tools/angel/.env        (copy .env.example)  — never commit or share this file.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import traceback
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import json                                   # noqa: E402

import tb_live as tl                          # noqa: E402
from angel_broker import AngelBroker          # noqa: E402
from notify import AppChannel, Telegram       # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
STATE_DIR = os.environ.get("TB_STATE_DIR") or os.path.join(HERE, "state")
STATE = os.path.join(STATE_DIR, "state.json")
OUTSIDE = os.path.join(STATE_DIR, "closed_outside_day")
HIST = os.path.join(STATE_DIR, "history.csv")
os.makedirs(STATE_DIR, exist_ok=True)
LOGF = os.path.join(STATE_DIR, f"log_{datetime.now(ZoneInfo('Asia/Kolkata')).date()}.txt")


def log(msg):
    line = f"{datetime.now(IST):%H:%M:%S} IST  {msg}"
    print(line, flush=True)
    with open(LOGF, "a", encoding="utf-8") as f:
        f.write(line + "\n")


CLOUD_DEFAULTS = {
    "login_mode": "onetap",          # "onetap" or "code"
    "morning_button": True,          # ask Start/Skip on Telegram each morning
    "gate_deadline": "09:05",        # no tap by then = no trading today
    "max_lots": 2,                   # hard cap whatever config says
    "max_daily_loss_rs": 25000,      # square off and stop for the day beyond this loss (0 = off)
    "max_entries_per_day": 3,
    "heartbeat_minutes": 60,         # short "still running" message (0 = off)
}


def load_env(cfg=None):
    env = {k: re.sub(r"\s+#.*$", "", v).strip() for k, v in os.environ.items()}   # systemd keeps inline comments
    p = os.path.join(HERE, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    need = ["ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_PIN"]
    if not cfg or cfg.get("login_mode", "onetap") != "code":
        need.append("ANGEL_TOTP_SECRET")
    miss = [k for k in need if not env.get(k)]
    if miss:
        sys.exit(f"Missing in tools/angel/.env: {', '.join(miss)}")
    return env


def load_cfg():
    cfg = dict(tl.DEFAULT_CFG)
    cfg.update(CLOUD_DEFAULTS)
    p = os.environ.get("TB_CONFIG") or os.path.join(HERE, "config.json")
    user = json.load(open(p)) if os.path.exists(p) else {}
    cfg.update(user)
    # 11 Dec 2026 (Amritpal: "Make crude change only", after claude/top-bottom-live-sleeves-hourly-stop-test): crude's 1% entry-day stop
    # is checked near the close (exit at the close) instead of live all day - hourly-order test +30%/yr vs +7%. An explicit
    # "entry_day_sl" in the bot's own config.json still wins.
    if cfg.get("symbol") == "CRUDEOILM" and "entry_day_sl" not in user:
        cfg["entry_day_sl"] = "close"
    m = os.path.join(STATE_DIR, "mode.json")          # Dry run / Live switch set from the Trend Desk app
    if os.path.exists(m):
        try:
            cfg["dry_run"] = not bool(json.load(open(m)).get("live"))
        except Exception:  # noqa: BLE001
            cfg["dry_run"] = True
    # 26 Nov 2026 (MCX sleeves): the session follows the exchange. MCX closes 23:30 IST while the US is on summer time, else 23:55.
    if cfg.get("session_close") == "auto":
        from zoneinfo import ZoneInfo as _Z
        cfg["session_close"] = "23:30" if datetime.now(_Z("America/New_York")).dst() else "23:55"
    if cfg.get("exchange") == "MCX":
        cl = datetime.strptime(cfg["session_close"], "%H:%M")
        cfg["close_check_time"] = (cl - timedelta(minutes=10)).strftime("%H:%M")
        cfg["roll_time"] = (cl - timedelta(minutes=20)).strftime("%H:%M")
    return cfg


def sess(cfg, which, minutes=0, seconds=0):
    """IST time of the session open / close (+ offset)."""
    return at(cfg.get("session_open" if which == "open" else "session_close") or ("09:15" if which == "open" else "15:30")) \
        + timedelta(minutes=minutes, seconds=seconds)


def app_status(tg, st, cfg, plan=None, running=True, q=None, note=""):
    if not hasattr(tg, "status"):
        return
    tg.status(dict(running=running, mode="LIVE" if not cfg.get("dry_run", True) else "DRY RUN", lots=st.lots or cfg["lots"],
                   pos=st.pos, qty=st.qty, contract=st.contract, entry=st.entry, entry_date=st.entry_date,
                   plan=tl.describe_plan(plan, st, cfg) if plan else None,
                   buy_lvl=(plan or {}).get("buy_lvl"), sell_lvl=(plan or {}).get("sell_lvl"), stop=(tl.entry_day_stop(st, cfg) if st.pos and st.entry_date == str(date.today()) else (plan or {}).get("prot")),
                   ltp=(q or {}).get("ltp"), high=(q or {}).get("high"), low=(q or {}).get("low"), note=note,
                   trades=st.trades[-8:]))


def ask_levels(tg, st, cfg, plan, when="today"):
    """put the approvals for a plan in front of the user (app mode): one per LEVEL, valid until that level is used."""
    keys = []
    # 5 Dec 2026: say what is actually traded - cash bots buy shares by risk, proxy bots trade the bank's futures on the BN signal
    if cfg.get("cash_symbol"):
        what = f"about Rs {int(cfg.get('risk_rs') or 5000):,} risk in {cfg['cash_symbol']} shares"
    elif cfg.get("proxy_symbol"):
        what = f"{st.lots or cfg['lots']} lot(s) {cfg['proxy_symbol']} FUT"
    else:
        what = f"{st.lots or cfg['lots']} lot(s) {cfg['symbol']} FUT"
    if st.pos == 0:
        if plan.get("buy_lvl"):
            k = f"BUY:{plan['buy_lvl']:.2f}"; keys.append(k)
            tg.ask(k, f"BUY {what} if {cfg['symbol']} FUT trades above {plan['buy_lvl']:,.2f} ({when})")
        if plan.get("sell_lvl") and not cfg.get("long_only"):
            k = f"SELL:{plan['sell_lvl']:.2f}"; keys.append(k)
            tg.ask(k, f"SELL {what} if {cfg['symbol']} FUT trades below {plan['sell_lvl']:,.2f} ({when})")
    elif plan.get("prot_is_sys") and not (cfg.get("long_only") and st.pos > 0):
        side = "SELL" if st.pos > 0 else "BUY"
        k = f"{side}:{plan['prot']:.2f}:REV"; keys.append(k)
        tg.ask(k, f"At the system stop {plan['prot']:,.2f}: REVERSE — {side} {2 * (st.lots or cfg['lots'])} lots"
                  f"{' ' + cfg['proxy_symbol'] + ' FUT' if cfg.get('proxy_symbol') else ''} in one go "
                  f"(exit + new {'short' if side == 'SELL' else 'long'}). Skip = exit only. ({when})")
    if hasattr(tg, "prune"):
        tg.prune(set(keys))
    return keys


def now():
    return datetime.now(IST)


def at(hhmm, d=None):
    h, m = map(int, hhmm.split(":"))
    d = d or now().date()
    return datetime(d.year, d.month, d.day, h, m, tzinfo=IST)


def wait_until(t, tg=None):
    while now() < t:
        if tg:
            tg.poll()
        time.sleep(min(20, max(1, (t - now()).total_seconds())))


def load_history(br: AngelBroker, today: date, git_pull: bool) -> pd.DataFrame:
    """continuous near-month daily bars up to yesterday: repo file (refreshed nightly from NSE
    bhavcopies by GitHub) + bars this bot recorded itself."""
    if git_pull:
        try:
            subprocess.run(["git", "-C", REPO, "pull", "-q", "--ff-only"], timeout=60, check=False)
        except Exception as e:  # noqa: BLE001
            log(f"git pull skipped: {e}")
    if br.cfg.get("exchange") == "MCX":
        return mcx_history(br, today)
    repo = pd.read_csv(os.path.join(REPO, "data/futures", br.cfg["symbol"] + ".csv"), index_col=0, parse_dates=True)
    repo = repo[["Open", "High", "Low", "Close"]]
    if os.path.exists(HIST):
        own = pd.read_csv(HIST, index_col=0, parse_dates=True)[["Open", "High", "Low", "Close"]]
        own = own[~own.index.isin(repo.index)]          # official bhavcopy wins
        repo = pd.concat([repo, own]).sort_index()
    hist = repo[repo.index < pd.Timestamp(today)]
    # fill any missing recent days from Angel candles (current contract)
    last = hist.index[-1].date()
    if (today - last).days > 1:
        ref = br.reference_contract(last + timedelta(days=1))
        bars = [b for b in br.daily_bars(ref, last + timedelta(days=1), today - timedelta(days=1)) if last < b[0] < today]
        if bars:
            add = pd.DataFrame([b[1:] for b in bars], index=pd.to_datetime([b[0] for b in bars]), columns=["Open", "High", "Low", "Close"])
            hist = pd.concat([hist, add]).sort_index()
            log(f"filled {len(add)} missing day(s) from Angel: {', '.join(str(d.date()) for d in add.index)}")
    return hist


def mcx_history(br: AngelBroker, today: date) -> pd.DataFrame:
    """26 Nov 2026 (MCX sleeves): no bhavcopy file for MCX, and Angel only serves LIVE contracts. History = the reference contract's
    own daily candles since it listed (real MCX prices, the levels the bot trades), with the bars this bot recorded itself
    (history.csv) for any older days. Levels jump at a roll as on any near-month series."""
    ref = br.reference_contract(today)
    bars = []
    for k in range(3):                                   # Angel's daily candles: up to ~2000 days a request; 3 x 600 days back
        e = today - timedelta(days=1 + 600 * k); s0 = e - timedelta(days=599)
        got = [b for b in br.daily_bars(ref, s0, e) if b[0] < today]
        bars = got + bars
        if len(got) < 300:
            break
        time.sleep(0.5)
    hist = pd.DataFrame([b[1:] for b in bars], index=pd.to_datetime([b[0] for b in bars]), columns=["Open", "High", "Low", "Close"])
    hist = hist[~hist.index.duplicated()].sort_index()
    if os.path.exists(HIST):
        own = pd.read_csv(HIST, index_col=0, parse_dates=True)[["Open", "High", "Low", "Close"]]
        own = own[(own.index < (hist.index[0] if len(hist) else pd.Timestamp(today))) & (own.index < pd.Timestamp(today))]
        hist = pd.concat([own, hist]).sort_index()
    log(f"MCX history: {len(hist)} days for {ref} ({hist.index[0].date() if len(hist) else '-'} -> {hist.index[-1].date() if len(hist) else '-'})")
    if len(hist) < 30:
        raise RuntimeError(f"only {len(hist)} days of {ref} history from Angel - too few to set levels")
    return hist


def morning_gate(cfg, tg, st, today) -> bool:
    """Start / Skip buttons. Returns True to trade today."""
    mode = "DRY RUN (no real orders)" if cfg.get("dry_run", True) else "LIVE"
    held = f"OPEN {'LONG' if st.pos > 0 else 'SHORT'} {abs(st.qty)} qty {st.contract}" if st.pos else "flat"
    deadline = at(cfg["gate_deadline"]).timestamp()
    ans = tg.choose(f"gate{today}", f"☀️ Top Bottom — {today:%a %d %b}\nMode: {mode}, {st.lots or cfg['lots']} lots\n"
                    f"Position: {held}\n\nStart trading today? (reply by {cfg['gate_deadline']} IST)",
                    [("▶️ Start", "start"), ("⏸️ Skip today", "skip")], deadline)
    if ans == "start":
        tg.send("▶️ Starting.")
        return True
    if st.pos != 0 and ans is None and cfg["login_mode"] == "onetap":
        tg.send("No reply, but a position is open — starting anyway to manage it (no new trades will be taken).")
        return "manage"
    msg = "⏸️ Skipped today." if ans == "skip" else "No reply — not trading today."
    if st.pos != 0:
        msg += " ⚠️ Your open position is protected only by the exchange stop order already placed."
    tg.send(msg); log(msg)
    return False


def angel_login(br, cfg, tg, restarted=False):
    src = br.env.get("TB_SESSION_FROM")
    if src:                                   # second bot (Nifty): reuse the main bot's session until 09:05 IST
        while now() < at("09:05"):
            if br.attach(src):
                return True
            time.sleep(15)
        if br.attach(src):
            return True
        log("main bot session not found by 09:05 IST: logging in separately")
    if cfg["login_mode"] != "code":
        br.login(); return True
    for attempt in range(2):
        code = tg.wait_code(("🔁 Bot restarted. " if restarted else "") +
                            "🔐 Reply with the 6-digit code from your Angel authenticator app.", time.time() + 240)
        if not code:
            tg.send("No code received — not trading today."); return False
        try:
            br.login(totp=code); return True
        except Exception as e:  # noqa: BLE001
            log(f"login failed: {e}")
            tg.send("❌ Login failed (code expired or wrong?). " + ("Send a fresh code." if attempt == 0 else "Not trading today."))
    return False


def pnl_today(st, today, ltp, prev_close=None, ref=None):
    """today's P&L for the daily loss limit. 4 Dec 2026 (BANKNIFTY short from 3 Dec squared off at -Rs 25,062 "daily" loss when
    today's real loss was -Rs 17,694): a position carried from an earlier day counts from YESTERDAY'S CLOSE (the contract's previous
    close from Angel's quote), not from its entry fill; trades opened today count from their fill."""
    td = str(today); pc = float(prev_close or 0)
    def carried(t):
        return t.get("EntryDate") != td and pc > 0 and (ref is None or t.get("Contract") == ref)
    r = 0.0
    for t in st.trades:
        if t.get("ExitDate") != td:
            continue
        if carried(t) and t.get("ExitFill") is not None and t.get("Qty"):
            sgn = 1 if str(t.get("Side", "")).upper().startswith("B") else -1
            r += (float(t["ExitFill"]) - pc) * sgn * abs(float(t["Qty"]))
        else:
            r += t.get("PnL_fill", 0) or 0
    if st.pos != 0 and st.trades and st.trades[-1].get("Fill"):
        base = pc if carried(st.trades[-1]) else st.trades[-1]["Fill"]
        r += (ltp - base) * st.qty
    return r


def account_flat(br: AngelBroker):
    """True only when Angel answers cleanly and holds none of this symbol's contracts; False when it holds some; None when unsure."""
    if getattr(br, "cash", None):                    # 5 Dec 2026 cash mode: delivery holdings + today's position of the cash instrument
        try:
            return not br.net_qty().get(br.cash)
        except Exception as e:  # noqa: BLE001
            log(f"holdings check failed {e}"); return None
    try:
        r = br.api.position()
    except Exception as e:  # noqa: BLE001
        log(f"position check failed {e}"); return None
    if not isinstance(r, dict) or not r.get("status"):
        return None
    for p in r.get("data") or []:
        if p.get("tradingsymbol") in br.contracts and int(float(p.get("netqty") or 0)) \
                and (not getattr(br, "proxy", None) or br.contracts[p["tradingsymbol"]].get("fam") == br.proxy):
            return False
    return True


def manual_fill(br: AngelBroker, st: tl.State):
    """Average price of today's closing trades in this contract from Angel's trade book (your own square-off), else None."""
    try:
        r = br.api.tradeBook(); side = "SELL" if st.qty > 0 else "BUY"; q = v = 0.0
        for t in (r or {}).get("data") or []:
            if t.get("tradingsymbol") == st.contract and str(t.get("transactiontype")).upper() == side:
                n = float(t.get("fillsize") or 0); q += n; v += n * float(t.get("fillprice") or 0)
        return v / q if q else None
    except Exception as e:  # noqa: BLE001
        log(f"trade book check failed {e}"); return None


def closed_outside(br: AngelBroker, st: tl.State, tg, ltp=None, where="") -> None:
    """23 Nov 2026 (Amritpal squared off the Bank Nifty future by hand for margin): the account is FLAT while the bot still holds
    a position -> cancel the bot's resting backstop stop (else it could open a fresh short / long), book the trade at the last price
    as 'Closed outside the bot', and stand flat. No order is sent."""
    if st.backstop_id:
        try:
            br.cancel(st.backstop_id); log(f"backstop {st.backstop_id} cancelled (position closed outside the bot)")
        except Exception as e:  # noqa: BLE001  (Angel often cancels it itself on a manual square-off)
            log(f"backstop cancel: {e}")
    px = manual_fill(br, st) or ltp
    if st.trades and not st.trades[-1].get("ExitDate"):
        t = st.trades[-1]; sign = 1 if st.qty > 0 else -1
        t.update(ExitDate=str(date.today()), Exit=round(px, 2) if px else None, ExitFill=round(px, 2) if px else None, Reason="Closed outside the bot",
                 PnL_fill=round((px - t.get("Fill", st.entry)) * sign * abs(st.qty), 0) if px else None)
    msg = (f"Position {st.contract} ({st.qty:+d}) was closed outside the bot{where} - backstop stop cancelled, bot now FLAT"
           + (f" (booked at about {px:,.2f})" if px else "") + ". No order sent. Check Angel's order book for anything else pending.")
    log(msg); tg.send("⚠️ " + msg)
    st.pos, st.qty, st.contract, st.backstop_id = 0, 0, None, None
    st.save(STATE)
    open(OUTSIDE, "w").write(str(date.today()))      # no new bot trades for the rest of today (e.g. the margin is short)


def reconcile(br: AngelBroker, st: tl.State, tg: Telegram) -> bool:
    if br.dry:
        return True
    held = br.net_qty()
    expect = {st.contract: st.qty} if st.pos != 0 else {}
    if held == expect:
        return True
    if getattr(br, "cash", None):
        # 5 Dec 2026 cash mode: the same shares may also be held outside the bot (another system / your own) - only the bot's own
        # quantity has to be there. Flat bot: nothing to check. Fewer shares than the bot holds: it manages what is there.
        h = int(held.get(br.cash, 0))
        if st.pos == 0 or h >= abs(st.qty):
            return True
        if h > 0:
            msg = f"⚠️ Angel holds {h} {br.cash}, the bot expected {st.qty} - the bot now manages {h}."
            log(msg); tg.send(msg); st.qty = h; st.save(STATE); return True
    # the exchange backstop may have filled while the bot was off
    if st.pos != 0 and not held and st.backstop_id:
        o = br.order(st.backstop_id)
        if o and o["status"] == "complete":
            msg = f"Backstop stop filled @ {o['avg']:,.2f} while the bot was off — now FLAT."
            log(msg); tg.send("⚠️ " + msg)
            if st.trades:
                st.trades[-1].update(ExitDate=str(date.today()), ExitFill=o["avg"], Reason="Backstop")
            st.pos, st.qty, st.contract, st.backstop_id = 0, 0, None, None
            st.save(STATE)
            return True
    if st.pos != 0 and not held and account_flat(br):   # closed by hand in Angel (e.g. margin) -> cancel the backstop, stand flat
        closed_outside(br, st, tg, where=" (found at start)")
        return True
    msg = f"🚨 Position mismatch — Angel shows {held or 'nothing'}, bot expects {expect or 'flat'}. Bot halted; fix in Angel or run --init."
    log(msg); tg.send(msg)
    return False


def main():
    global STATE, HIST
    args = set(sys.argv[1:])
    os.makedirs(STATE_DIR, exist_ok=True)
    cfg = load_cfg(); env = load_env(cfg)
    if cfg.get("dry_run", True):          # dry-run keeps its own book so a pretend trade never leaks into live
        STATE = os.path.join(STATE_DIR, "state_dry.json")
    if (env.get("TB_CHANNEL") or cfg.get("channel")) == "app":
        tg = AppChannel(os.path.join(STATE_DIR, "app"), log)
        cfg["morning_button"] = False          # in the app, each LEVEL is approved instead of a morning Start
    else:
        tg = Telegram(env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_CHAT_ID"), log)
    today = now().date()
    if today.weekday() >= 5 and "--check" not in args:
        log("weekend — nothing to do"); return
    started = os.path.join(STATE_DIR, f"started_{today}")
    restarted = os.path.exists(started)
    manage_only = False
    if cfg["morning_button"] and tg.on and "--check" not in args and not restarted:
        wait_until(at("08:30"))
        go = morning_gate(cfg, tg, tl.State.load(STATE), today)
        if not go:
            return
        manage_only = go == "manage"
        open(started, "w").write("manage" if manage_only else "start")
    elif restarted:
        manage_only = open(started).read() == "manage"
    br = AngelBroker(cfg, env, log, cache_dir=STATE_DIR)
    if not angel_login(br, cfg, tg, restarted):
        return
    try:
        hist = load_history(br, today, git_pull="--no-pull" not in args)
        if "--init" in args or not os.path.exists(STATE):
            st = tl.init_flat_state(hist, cfg)
            st.lots = cfg["lots"]
            st.save(STATE)
            log(f"state initialised FLAT (spent levels: top {st.used_T}, bottom {st.used_B})")
        st = tl.State.load(STATE)
        st.lots = min(int(st.lots or cfg["lots"]), int(cfg["lots"]), int(cfg["max_lots"]))
        if st.pos == 0:                       # 26 Nov 2026: flat -> take the lots set in the app (MCX basket sizing)
            st.lots = min(int(cfg["lots"]), int(cfg["max_lots"]))
        if st.halted and "--resume" not in args:
            tg.send("Bot is HALTED from an earlier problem. Check Angel, then run with --resume."); log("halted"); return
        st.halted = False
        if not reconcile(br, st, tg):
            return
        day = tl.TradingDay(today, hist, st, cfg, br, tg, tg, log=log, state_path=STATE)
        if "--check" in args:
            print(tl.describe_plan(day.plan, st, cfg))
            ask_levels(tg, st, cfg, day.plan, "next session"); app_status(tg, st, cfg, day.plan, running=False, note="checked")
            return
        if now() >= sess(cfg, "close"):
            log("market already closed"); return
        app_status(tg, st, cfg, day.plan, note="waiting for 08:55 IST")
        wait_until(sess(cfg, "open", minutes=-20), tg)
        day.start()
        ask_levels(tg, st, cfg, day.plan, "today")
        app_status(tg, st, cfg, day.plan, note="waiting for the open")
        mode = "DRY RUN (no real orders)" if br.dry else "LIVE"
        if os.path.exists(OUTSIDE) and open(OUTSIDE).read().strip() == str(date.today()):
            manage_only = True; log("position was closed outside the bot today -> no new trades today")
        if manage_only:
            day.done_for_day = True
        tg.keyboard(f"Bot running — {mode}, {st.lots} lots" + (" (managing the open position only)" if manage_only else "")
                    + ".\nUse the buttons below any time: 📊 Status · ⛔ Stop new trades · 🔴 Square off")
        wait_until(sess(cfg, "open", seconds=5), tg)
        ref = day.ref
        q = br.quote(ref)
        tries = 0
        while q["open"] <= 0 and tries < 30:
            time.sleep(10); tries += 1; q = br.quote(ref)
        if q["open"] <= 0 or not br.traded_today(ref):
            log("no trading today (holiday?)"); tg.send("No trading today (exchange holiday?)."); return
        if now() < sess(cfg, "open", minutes=2):
            day.on_open(q)
        else:
            day.late_start(q)
        last_q, stopped = q, False
        loss_hit, flat_key, next_beat = False, None, time.time() + 60 * cfg["heartbeat_minutes"]
        next_sync, flat_seen = time.time() + 60, 0
        roll_t, close_t = at(cfg["roll_time"]), at(cfg["close_check_time"])
        while now() < sess(cfg, "close", minutes=-1):
            for cmd in tg.poll():
                if cmd == "/status":
                    tg.send(f"{tl.describe_plan(day.plan, st, cfg)}\nLTP {last_q['ltp']:,.2f}  H {last_q['high']:,.2f}  L {last_q['low']:,.2f}"
                            + ("\n(stopped: no new entries)" if stopped else ""))
                elif cmd == "/stop":
                    stopped = True; day.done_for_day = True
                    tg.send("Stopped: no new entries today. Open position + its stop stay. /flat to exit now.")
                elif cmd == "/flat":
                    if st.pos == 0:
                        tg.send("No open position.")
                    else:
                        flat_key = f"flat{int(time.time())}"
                        tg.ask(flat_key, f"Square off {st.contract} ({st.qty:+d}) at market now?")
                elif cmd == "/help":
                    tg.send("/status – plan and price\n/stop – no new entries today\n/flat – exit the position now")
            try:
                last_q = br.quote(ref)
            except Exception as e:  # noqa: BLE001
                log(f"quote error {e}"); time.sleep(5); continue
            if not br.dry and st.pos != 0 and time.time() >= next_sync:      # 23 Nov 2026: notice a square-off done by hand in Angel
                next_sync = time.time() + 60
                fl = account_flat(br)
                flat_seen = (flat_seen + 1) if fl else 0
                if flat_seen >= 2:                                             # two clean "flat" answers a minute apart - not an API blip
                    closed_outside(br, st, tg, ltp=last_q["ltp"]); day.done_for_day = True; flat_seen = 0
            if flat_key and tg.get(flat_key) is not None:
                if tg.get(flat_key) and st.pos != 0:
                    day.exit_position("Manual square-off", last_q["ltp"]); day.done_for_day = True; st.save(STATE)
                flat_key = None
            # ---- hard limits
            pl = pnl_today(st, today, last_q["ltp"], last_q.get("prev_close"), ref)
            if cfg["max_daily_loss_rs"] and not loss_hit and pl <= -abs(cfg["max_daily_loss_rs"]):
                loss_hit = True
                if st.pos != 0:
                    day.exit_position("Daily loss limit", last_q["ltp"]); st.save(STATE)
                day.done_for_day = True
                tg.send(f"🛑 Daily loss limit hit (₹{pl:,.0f}). Squared off, no more trades today.")
            if sum(1 for t in st.trades if t.get("EntryDate") == str(today)) >= cfg["max_entries_per_day"]:
                day.done_for_day = True
            if cfg["heartbeat_minutes"] and time.time() >= next_beat:
                next_beat = time.time() + 60 * cfg["heartbeat_minutes"]
                tg.send(f"💓 Running. {cfg['symbol']} {last_q['ltp']:,.0f} · "
                        + (f"{'LONG' if st.pos > 0 else 'SHORT'} {abs(st.qty)} · P&L today ₹{pl:,.0f}" if st.pos else f"flat · P&L today ₹{pl:,.0f}"))
            day.tick(last_q)
            if hasattr(tg, "status") and int(time.time()) % 10 < cfg["poll_seconds"]:
                app_status(tg, st, cfg, day.plan, q=last_q, note="stopped: no new entries" if stopped else "")
            if now() >= roll_t:
                day.roll()
            if now() >= close_t:
                day.before_close(last_q)
            if st.halted:
                break
            time.sleep(cfg["poll_seconds"])
        # ---- after the close: record today's bar
        # 27 Nov 2026: MCX closes 23:55 IST in winter - close + 5 min was past midnight, when Angel's session has ended, and every MCX
        # bot crashed ("quote failed") before saving the day. Record the day by 23:58 IST, and fall back to the last live quote.
        wait_until(min(sess(cfg, "close", minutes=5), at("23:58")), tg)
        try:
            bars = [b for b in br.daily_bars(ref, today, today) if b[0] == today]
        except Exception as e:  # noqa: BLE001
            log(f"daily bar read failed: {e}"); bars = []
        if bars:
            b = bars[-1]; bar = dict(Open=b[1], High=b[2], Low=b[3], Close=b[4])
        else:
            try:
                q = br.quote(ref)
            except Exception as e:  # noqa: BLE001
                log(f"closing quote failed ({e}) - using the last price seen"); q = last_q
            bar = dict(Open=q["open"], High=q["high"], Low=q["low"], Close=q["ltp"])
        new_hist = day.end_of_day(bar)
        own = pd.read_csv(HIST, index_col=0, parse_dates=True) if os.path.exists(HIST) else pd.DataFrame(columns=["Open", "High", "Low", "Close"])
        own.loc[pd.Timestamp(today)] = [bar["Open"], bar["High"], bar["Low"], bar["Close"]]
        own.sort_index().to_csv(HIST, index_label="Date")
        tomorrow = tl.make_plan(new_hist, st, cfg)
        tg.send(f"Day closed. {cfg['symbol']} fut close {bar['Close']:,.2f}.\n\n" + tl.describe_plan(tomorrow, st, cfg))
        ask_levels(tg, st, cfg, tomorrow, "next session")
        app_status(tg, st, cfg, tomorrow, running=False, note="day closed")
        log("done")
    except Exception:  # noqa: BLE001
        err = traceback.format_exc()
        log(err)
        tg.send("🚨 Bot crashed:\n" + err[-1500:] + "\nThe exchange backstop stop (if in a trade) is still in place.")
        raise
    finally:
        br.logout()


if __name__ == "__main__":
    main()
