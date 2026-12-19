"""Top Bottom live trading core — the same rules as tools/topbottom_backtest.run_live,
driven intraday by price polling instead of daily bars.

Design (SEBI 2026: no market / IOC orders for API algos):
  * The bot WATCHES the near-month future (the same contract the backtest series uses)
    and, when a level trades, sends a marketable LIMIT order (ltp +/- slippage) and
    re-prices it until filled ("chase").
  * While a position is open, a resting STOP-LOSS-LIMIT "backstop" order sits at the
    exchange slightly beyond the system stop, so the position is still protected if
    this computer / internet dies.
  * Entries (and stop-and-reverse) can require approval on Telegram.

This file has no broker or Telegram code; those are injected (angel_broker.py, notify.py),
so the exact same logic runs in the simulator (sim_check.py).
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.dirname(HERE))              # tools/ (append: tools/notify.py must not shadow angel/notify.py)
from topbottom_backtest import confirmed_swings     # noqa: E402  (identical top/bottom logic)

EPS = 1e-6


# --------------------------------------------------------------------------- config / state
DEFAULT_CFG = {
    "symbol": "BANKNIFTY",
    "lots": 2,
    "buffer_pts": 25,
    "buffer_pct": None,              # 24 Nov 2026: stock futures use a % buffer (0.05%, as tested) instead of points
    "day_sl_pct": 1.0,
    "max_sl_pct": 2.0,
    "be_pct": 2.0,
    "gap_pct": 1.0,                  # open beyond a level by more than this %: no new trade (tested: 1% beats 2%)
    "glitch_pts": 0,                 # >0: a top/bottom closer than this many points to the last close
    "glitch_buf_pct": 0.5,           #     gets a % buffer (Swaycharts: 1%, cut to 0.5% in 2023) instead of buffer_pts
    "event_exit": True,              # exit a PROFITABLE position at the close before a major event, no entries on the day
    "event_dates": ["2017-02-01", "2018-02-01", "2019-02-01", "2019-05-23", "2019-07-05", "2020-02-01",
                    "2021-02-01", "2022-02-01", "2023-02-01", "2024-02-01", "2024-06-04", "2024-07-23",
                    "2025-02-01", "2026-02-01", "2027-02-01"],   # Union Budgets + general-election results
    "use_once": True,
    "entry_day_sl": "intraday",      # "intraday" = real 1% stop all day; "close" = check at 15:20 only (backtest style)
    "confirm_entries": True,         # ask on Telegram before a NEW entry
    "confirm_reversals": True,       # ask before stop-and-reverse at a system point
    "no_reply": "skip",              # what to do if you don't answer by the open: "skip" or "trade"
    "slippage_pct": 0.2,             # marketable-limit offset from LTP
    "backstop_pct": 0.5,             # exchange stop sits this far beyond the bot's stop
    "poll_seconds": 2,
    "close_check_time": "15:20",
    "roll_time": "15:10",
    "gap_alert_profit_pct": 3.0,     # 23 Nov 2026: alert only (no order) when an open trade was >= this % in profit at the last close ...
    "gap_alert_pct": 0.5,            # ... and today OPENS >= this % further in its favour ("consider booking"); 0 = off
    "next_month_on_expiry_day": True,
    "dry_run": True,                 # True = real prices, simulated orders (nothing sent to Angel)
    "start_date": None,
    "long_only": False,              # buy only (Nifty): no short entries; a long stopped at the system point just exits
    # 26 Nov 2026 (MCX commodity sleeves, claude/top-bottom-mcx-minis-test.md)
    "exchange": "NFO",               # "MCX" for commodities
    "session_open": "09:15",         # MCX: 09:00
    "session_close": "15:30",        # MCX: "auto" = 23:30 while the US is on summer time, else 23:55
    "roll_days": 0,                  # MCX: move to the next contract this many days before expiry (tender period)
    "trend_200d": False,             # buy only while the last close is above its 200-day average (silver, natural gas)
}


@dataclass
class State:
    pos: int = 0                 # +1 long, -1 short, 0 flat
    lots: int = 0
    entry: float = 0.0           # system entry price (reference series)
    entry_date: str | None = None
    be_on: bool = False
    used_T: float | None = None
    used_B: float | None = None
    contract: str | None = None  # trading symbol held
    qty: int = 0                 # signed quantity held
    backstop_id: str | None = None
    halted: bool = False
    trades: list = field(default_factory=list)

    @classmethod
    def load(cls, path):
        if not os.path.exists(path):
            return cls()
        d = json.load(open(path))
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    def save(self, path):
        tmp = path + ".tmp"
        json.dump(asdict(self), open(tmp, "w"), indent=2, default=str)
        os.replace(tmp, path)


def same(a, b):
    return a is not None and b is not None and not (isinstance(a, float) and math.isnan(a)) and abs(a - b) < EPS


# --------------------------------------------------------------------------- daily plan (mirrors run_live exactly)
def levels(hist: pd.DataFrame):
    """latest confirmed top / bottom known at the end of the last bar in hist."""
    T, B, _ = confirmed_swings(hist["Close"].to_numpy(float), 0.0)
    t, b = T[-1], B[-1]
    return (None if np.isnan(t) else float(t)), (None if np.isnan(b) else float(b))


def level_buffer(level: float, last_close: float, cfg: dict) -> float:
    """points added beyond a top / bottom. A shallow ("glitch") level close to the last close
    gets a percentage buffer when glitch_pts is set."""
    g = cfg.get("glitch_pts") or 0
    if g and abs(level - last_close) < g:
        return level * cfg.get("glitch_buf_pct", 0.5) / 100
    if cfg.get("buffer_pct"):
        return level * float(cfg["buffer_pct"]) / 100
    return cfg["buffer_pts"]


def make_plan(hist: pd.DataFrame, st: State, cfg: dict) -> dict:
    top, bot = levels(hist)
    lc = float(hist["Close"].iloc[-1])
    bt = level_buffer(top, lc, cfg) if top is not None else 0.0
    bb = level_buffer(bot, lc, cfg) if bot is not None else 0.0
    buy_lvl = top + bt if top is not None and (not cfg["use_once"] or not same(top, st.used_T)) else None
    sell_lvl = bot - bb if bot is not None and (not cfg["use_once"] or not same(bot, st.used_B)) else None
    plan = dict(date=str(hist.index[-1].date()), top=top, bot=bot, buy_lvl=buy_lvl, sell_lvl=sell_lvl,
                prot=None, prot_is_sys=False, reverse_lvl=None)
    if st.pos != 0:
        ent = st.entry
        prot = ent * (1 - st.pos * cfg["max_sl_pct"] / 100)
        if st.pos > 0 and bot is not None:
            prot = max(prot, bot - bb)
        if st.pos < 0 and top is not None:
            prot = min(prot, top + bt)
        if st.be_on:
            prot = max(prot, ent) if st.pos > 0 else min(prot, ent)
        is_sys = (st.pos > 0 and sell_lvl is not None and abs(prot - sell_lvl) < EPS) or \
                 (st.pos < 0 and buy_lvl is not None and abs(prot - buy_lvl) < EPS)
        plan.update(prot=prot, prot_is_sys=bool(is_sys), reverse_lvl=(sell_lvl if st.pos > 0 else buy_lvl) if is_sys else None)
    return plan


def init_flat_state(hist: pd.DataFrame, cfg: dict) -> State:
    """Start flat; a top/bottom price has ALREADY broken is spent (same as run_live start_flat_on)."""
    st = State()
    c = hist["Close"].to_numpy(float); h = hist["High"].to_numpy(float); l = hist["Low"].to_numpy(float)
    T, B, _ = confirmed_swings(c, 0.0)
    n = len(c)
    for arr, is_top in ((T, True), (B, False)):
        v = arr[n - 1]
        if np.isnan(v):
            continue
        buf = level_buffer(float(v), float(c[-1]), cfg)
        k = int(np.argmax(arr == v))
        seg_h, seg_l = h[k + 1:n], l[k + 1:n]
        if is_top and len(seg_h) and seg_h.max() >= v + buf:
            st.used_T = float(v)
        if not is_top and len(seg_l) and seg_l.min() <= v - buf:
            st.used_B = float(v)
    return st


def entry_day_stop(st, cfg):
    return st.entry * (1 - st.pos * cfg["day_sl_pct"] / 100)


def describe_plan(plan: dict, st: State, cfg: dict) -> str:
    f = lambda x: f"{x:,.2f}"
    L = [f"TOP BOTTOM {cfg['symbol']} FUT — plan for the session after {plan['date']}",
         f"Prev top {f(plan['top']) if plan['top'] else '-'} | prev bottom {f(plan['bot']) if plan['bot'] else '-'}"]
    if st.pos == 0:
        L.append("Position: FLAT")
        L.append(f"BUY {st.lots or cfg['lots']} lots above {f(plan['buy_lvl'])}" if plan["buy_lvl"] else "No buy: awaiting new top")
        if cfg.get("long_only"):
            L.append("No sells: buy only")
        else:
            L.append(f"SELL {st.lots or cfg['lots']} lots below {f(plan['sell_lvl'])}" if plan["sell_lvl"] else "No sell: awaiting new bottom")
        L.append(f"Entry-day stop {cfg['day_sl_pct']}% from entry ({cfg['entry_day_sl']})")
    else:
        side = "LONG" if st.pos > 0 else "SHORT"
        L.append(f"Position: {side} {st.lots} lots from {f(st.entry)} ({st.entry_date}) in {st.contract}")
        if st.entry_date == str(plan.get("today") or date.today()):     # 27 Nov 2026: entry day - plan made while flat has no prot
            L.append(f"Entry-day stop {f(entry_day_stop(st, cfg))} ({cfg['day_sl_pct']}% from entry, {cfg['entry_day_sl']})")
        if plan.get("prot") is not None:
            L.append(f"Stop {f(plan['prot'])}" + ((" = system point → exit (buy only)" if cfg.get("long_only") and st.pos > 0 else " = system point → reverse")
                                                   if plan["prot_is_sys"] else (" (breakeven)" if st.be_on else "")))
    L.append(f"Open beyond a level by > {cfg['gap_pct']}%: no new trade")
    return "\n".join(L)


# --------------------------------------------------------------------------- the trading day
class TradingDay:
    """One session. Call: start() -> on_open() -> tick() repeatedly -> end_of_day(bar)."""

    def __init__(self, today: date, hist: pd.DataFrame, st: State, cfg: dict, broker, notify, approvals,
                 log=print, state_path: str | None = None):
        self.today, self.hist, self.st, self.cfg = today, hist, st, cfg
        self.br, self.nt, self.ap, self.log = broker, notify, approvals, log
        self.state_path = state_path
        self.plan = make_plan(hist, st, cfg)
        self.ref = broker.reference_contract(today)            # contract the levels are measured on
        self.open_px = None
        self.done_for_day = False       # after a non-system stop-out: no new entries today (as backtest)
        self.entered_today = st.entry_date == str(today)
        self.close_checked = False
        self.rolled = False
        self.keys = {}
        self._since_entry = (float("-inf"), float("inf"))
        ev = [pd.Timestamp(x).date() for x in cfg.get("event_dates", [])] if cfg.get("event_exit") else []
        self.event_today = today in ev
        # eve = the last weekday before an event (only weekends in between)
        self.event_eve = any((pd.Timestamp(e) - pd.offsets.BDay(1)).date() == today for e in ev)
        if self.event_today:
            self.done_for_day = True
        # 26 Nov 2026: trend filter (MCX silver / natural gas: buy only while above the 200-day average, as tested)
        self.trend_ok = True
        if cfg.get("trend_200d"):
            cl = hist["Close"]
            if len(cl) >= 200:
                self.trend_ok = bool(cl.iloc[-1] > cl.iloc[-200:].mean())
            else:
                self.log(f"trend filter: only {len(cl)} days of history (needs 200) - not applied today")

    # ---- helpers
    def save(self):
        if self.state_path:
            self.st.save(self.state_path)

    def say(self, msg):
        self.log(msg)
        self.nt.send(msg)

    def lots_qty(self, contract, lots):
        if self.cash:
            return self.cash_qty()
        return lots * self.br.lot_size(contract)

    @property
    def cash(self):
        """5 Dec 2026: cash mode - orders in the NSE cash instrument (cfg cash_symbol), signals and stops still from the futures."""
        return getattr(self.br, "cash", None) if self.cfg.get("cash_symbol") else None

    def cash_qty(self):
        """shares so that the WORST stop (max_sl_pct) loses risk_rs: qty = risk_rs / (price x max_sl_pct); capped by cash_max_rs."""
        px = float(self.br.quote(self.cash)["ltp"])
        c = self.cfg
        q = int(float(c.get("risk_rs") or 5000) / (px * c["max_sl_pct"] / 100))
        cap = float(c.get("cash_max_rs") or 0)
        if cap:
            q = min(q, int(cap / px))
        return max(q, 0)

    @property
    def proxy(self):
        """5 Dec 2026: proxy mode - orders in another symbol's futures (cfg proxy_symbol, e.g. SBIN on the Bank Nifty signal)."""
        return getattr(self.br, "proxy", None) if self.cfg.get("proxy_symbol") else None

    @property
    def alt(self):
        """orders go to a different instrument than the signal (cash or proxy): stops are watched on the signal, the exchange stop
        is converted by the price ratio."""
        return bool(self.cash or self.proxy)

    def to_cash(self, fut_px, con=None):
        """a signal-futures price level -> the traded instrument's price now (both quotes taken together)."""
        con = con or self.cash or self.st.contract or self.trade_contract()
        f = float(self.br.quote(self.ref)["ltp"]); c = float(self.br.quote(con)["ltp"])
        return fut_px * c / f if f > 0 else fut_px

    def trade_contract(self):
        """contract for NEW positions"""
        if self.cash:
            return self.cash
        if self.proxy:
            pc = self.br.proxy_contract(self.today)
            if self.cfg["next_month_on_expiry_day"] and self.br.expiry(pc) == self.today:
                return self.br.next_contract(pc)
            return pc
        if self.cfg["next_month_on_expiry_day"] and self.br.expiry(self.ref) == self.today:
            return self.br.next_contract(self.ref)
        return self.ref

    def approved(self, key):
        need = self.cfg["confirm_reversals"] if key.endswith("REV") else self.cfg["confirm_entries"]
        if not need:
            return True
        a = self.ap.get(key)
        if a is None:
            return None if not self.open_px else (self.cfg["no_reply"] == "trade")
        return a

    # ---- before the open
    def start(self):
        st, p, c = self.st, self.plan, self.cfg
        if not st.lots:
            st.lots = c["lots"]
        self.say(describe_plan(p, st, c))
        # approval keys name the LEVEL, not the day: an approval given the evening before (or on an earlier day for the
        # same, still unused level) stays valid until that level is used
        if st.pos == 0 and not self.trend_ok:
            self.say(f"{c['symbol']}: last close is under its 200-day average - no buys today (trend filter).")
        if st.pos == 0:
            if p["buy_lvl"] and self.trend_ok:
                self.keys["BUY"] = f"BUY:{p['buy_lvl']:.2f}"
                if c["confirm_entries"]:
                    self.ap.ask(self.keys["BUY"], f"Approve BUY {'about Rs ' + format(int(c.get('risk_rs') or 5000), ',') + ' risk in ' + c['cash_symbol'] + ' (cash)' if c.get('cash_symbol') else str(st.lots) + ' lots ' + (c.get('proxy_symbol') or c['symbol']) + ' FUT'} when {c['symbol']} FUT trades above {p['buy_lvl']:,.2f} today?")
            if p["sell_lvl"] and not c.get("long_only"):
                self.keys["SELL"] = f"SELL:{p['sell_lvl']:.2f}"
                if c["confirm_entries"]:
                    self.ap.ask(self.keys["SELL"], f"Approve SELL {st.lots} lots {c['symbol']} FUT below {p['sell_lvl']:,.2f} today?")
        elif p["prot_is_sys"] and not (c.get("long_only") and st.pos > 0):
            self.keys["REV"] = f"{'SELL' if st.pos > 0 else 'BUY'}:{p['prot']:.2f}:REV"
            if c["confirm_reversals"]:
                side = "SELL" if st.pos > 0 else "BUY"
                self.ap.ask(self.keys["REV"], f"If the stop {p['prot']:,.2f} hits, also REVERSE ({side} {st.lots} lots)? "
                                              f"No = exit only.")

    # ---- at 09:15
    def on_open(self, q):
        self.open_px = q["open"]
        self.log(f"open {self.open_px}")
        if self.st.pos != 0:
            self.place_backstop()
        self.gap_alert(q)
        self.tick(q)

    def gap_alert(self, q):
        """23 Nov 2026 (claude/tb-gap-book-test): a message only - the system keeps the trade. Backtest 2007-26: booking on such gaps
        was roughly neutral (better some years, worse others), so it's the trader's call."""
        st, c = self.st, self.cfg
        if st.pos == 0 or not c.get("gap_alert_pct") or not q.get("open") or not st.entry:
            return
        lc = float(self.hist["Close"].iloc[-1]); op = float(q["open"])
        prof = (lc - st.entry) / st.entry * 100 * st.pos; gap = (op - lc) / lc * 100 * st.pos
        if prof >= c.get("gap_alert_profit_pct", 3.0) and gap >= c["gap_alert_pct"]:
            now_pts = (op - st.entry) * st.pos
            self.say(f"💰 Gap in your favour: {'LONG' if st.pos > 0 else 'SHORT'} {st.contract} was {prof:+.1f}% at the last close and opened "
                     f"{gap:+.1f}% further ({op:,.2f}, {now_pts:+,.0f} pts). Consider booking - the system itself keeps the trade "
                     f"(stop {self.plan['prot']:,.2f}). To book: 🔴 Square off.")

    def late_start(self, q):
        """Bot started after the open: a level that already traded while the bot was off
        is marked used (no late chase entry). Stops are still honoured on the next tick."""
        st, p = self.st, self.plan
        self.open_px = q["open"]
        if st.pos == 0 and not self.entered_today:
            if p["buy_lvl"] is not None and q["high"] >= p["buy_lvl"] and not same(p["top"], st.used_T):
                st.used_T = p["top"]
                self.say(f"Started late: BUY level {p['buy_lvl']:,.2f} already traded today — skipped (level used).")
            if p["sell_lvl"] is not None and q["low"] <= p["sell_lvl"] and not same(p["bot"], st.used_B):
                st.used_B = p["bot"]
                self.say(f"Started late: SELL level {p['sell_lvl']:,.2f} already traded today — skipped (level used).")
        if st.pos != 0:
            self.place_backstop(self.day_backstop())
        self.save()
        self.tick(q)

    # ---- every poll
    def tick(self, q):
        if self.st.halted:
            return
        st, p, c = self.st, self.plan, self.cfg
        hi, lo, ltp = q["high"], q["low"], q["ltp"]
        o = self.open_px
        if st.pos != 0 and not self.entered_today:
            prot = p["prot"]
            hit = (st.pos > 0 and lo <= prot + EPS) or (st.pos < 0 and hi >= prot - EPS)
            if hit:
                side = st.pos
                is_sys = p["prot_is_sys"]
                gap_open = (side > 0 and o < prot) or (side < 0 and o > prot)
                reason = "System point" if is_sys else ("Breakeven" if st.be_on else "Max SL")
                ref_px = min(o, prot) if side > 0 else max(o, prot)          # backtest booking price
                reverse = False
                if is_sys and c.get("long_only") and side > 0:
                    pass                                                   # buy only: exit, no reversal (as run_live long_only)
                elif is_sys:
                    lvl = p["reverse_lvl"]
                    if side > 0:
                        st.used_B = p["bot"]
                    else:
                        st.used_T = p["top"]
                    gapped = gap_open and abs(o - lvl) / lvl * 100 > c["gap_pct"]
                    ok = self.approved(self.keys["REV"]) if "REV" in self.keys else True
                    reverse = (not gapped) and bool(ok)
                    if gapped:
                        self.say(f"Opened > {c['gap_pct']}% beyond the system point: exit only, no reversal.")
                self.exit_position(reason + (" (gap)" if gap_open else ""), ref_px)
                if reverse:
                    self.enter(-side, ref_px, "Reverse at system point")
                    self.entered_today = True
                else:
                    self.done_for_day = True
                self.save()
                return
        if st.pos != 0 and self.entered_today and c["entry_day_sl"] == "intraday":
            h0, l0 = self._since_entry
            self._since_entry = (max(h0, ltp), min(l0, ltp))
            stop = st.entry * (1 - st.pos * c["day_sl_pct"] / 100)
            if (st.pos > 0 and self._since_entry[1] <= stop) or (st.pos < 0 and self._since_entry[0] >= stop):
                self.exit_position("Entry-day SL", stop)
                self.done_for_day = True
                self.save()
                return
        if st.pos == 0 and not self.done_for_day:
            self.check_entries(hi, lo, ltp)

    def check_entries(self, hi, lo, ltp):
        st, p, c = self.st, self.plan, self.cfg
        o = self.open_px
        go_l = self.trend_ok and p["buy_lvl"] is not None and hi >= p["buy_lvl"] and not same(p["top"], st.used_T)
        go_s = (not c.get("long_only")) and p["sell_lvl"] is not None and lo <= p["sell_lvl"] and not same(p["bot"], st.used_B)
        if go_l and go_s:
            go_l = abs(o - p["buy_lvl"]) <= abs(o - p["sell_lvl"])
            go_s = not go_l
        if go_l:
            st.used_T = p["top"]
            lvl = p["buy_lvl"]
            if o > lvl and (o - lvl) / lvl * 100 > c["gap_pct"]:
                self.say(f"BUY level {lvl:,.2f} gapped over by > {c['gap_pct']}% at the open: no trade (level used).")
            elif not self.approved(self.keys.get("BUY", "")):
                self.say(f"BUY level {lvl:,.2f} traded but the entry was not approved: no trade (level used).")
            else:
                self.enter(1, max(o, lvl), "Buy above prev top")
                self.entered_today = True
            self.save()
        elif go_s:
            st.used_B = p["bot"]
            lvl = p["sell_lvl"]
            if o < lvl and (lvl - o) / lvl * 100 > c["gap_pct"]:
                self.say(f"SELL level {lvl:,.2f} gapped under by > {c['gap_pct']}% at the open: no trade (level used).")
            elif not self.approved(self.keys.get("SELL", "")):
                self.say(f"SELL level {lvl:,.2f} traded but the entry was not approved: no trade (level used).")
            else:
                self.enter(-1, min(o, lvl), "Sell below prev bottom")
                self.entered_today = True
            self.save()

    # ---- 5 Dec 2026 proxy bots (Bank Nifty signal -> SBIN / AXISBANK futures): one at a time, and only inside the F&O margin room
    def _lock_path(self):
        p = self.cfg.get("group_lock")
        if not p:
            return None
        return p + (".dry" if getattr(self.br, "dry", True) else "")

    def _lock_take(self):
        """True when this bot may open: the group lock is free (or stale = its owner is flat) and is now ours."""
        p = self._lock_path()
        if not p:
            return True
        me = os.path.abspath(self.state_path or "")
        for _ in range(2):
            try:
                fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, me.encode()); os.close(fd); return True
            except FileExistsError:
                try:
                    own = open(p).read().strip()
                except OSError:
                    own = ""
                if own == me:
                    return True
                try:
                    busy = bool(json.load(open(own)).get("pos")) if own else False
                except Exception:  # noqa: BLE001
                    busy = False
                if busy:
                    self.owner = own; return False
                try:
                    os.remove(p)                      # stale: the owner is flat
                except OSError:
                    pass
        return False

    def _lock_free(self):
        p = self._lock_path()
        try:
            if p and open(p).read().strip() == os.path.abspath(self.state_path or ""):
                os.remove(p)
        except OSError:
            pass

    def _margin_ok(self, con, qty):
        """None when the new position fits the server's F&O room (SEBI cash half + your pledge budget), else the reason. Live only."""
        f = self.cfg.get("fo_room_file")
        # 6 Dec 2026 (Amritpal: "I dont want a shortfall"): every live NSE futures bot (Bank Nifty, stock futures) checks the room,
        # not only the proxy bots. Cash (share) bots and MCX are outside it (MCX trades after the server's 15:30 room update).
        if not f and not self.cash and getattr(self.br, "ex", "NFO") == "NFO" and os.path.isdir("/opt/trenddesk/var"):
            f = "/opt/trenddesk/var/fo_room.json"
        if not f or self.cash or getattr(self.br, "dry", True):
            return None
        try:
            r = json.load(open(f))
        except Exception:  # noqa: BLE001
            return "the server's margin room is not available (server down?)"
        if time.time() - float(r.get("at") or 0) > 1800:
            return "the server's margin room is more than 30 minutes old"
        try:
            px = float(self.br.quote(con)["ltp"])
        except Exception as e:  # noqa: BLE001
            return f"no price for {con} ({e})"
        need = px * qty * float(self.cfg.get("margin_pct") or (15 if str(self.cfg.get("symbol")) in ("BANKNIFTY", "NIFTY", "FINNIFTY", "MIDCPNIFTY") else 25)) / 100 * (1 + float(r.get("buf") or 0))
        if need > float(r.get("room") or 0):
            return f"needs about Rs {need:,.0f} margin, room is Rs {float(r.get('room') or 0):,.0f} (keeps you clear of a cash shortfall)"
        return None

    # ---- order actions
    def enter(self, side, sys_px, why):
        st = self.st
        con = self.trade_contract()
        qty = self.lots_qty(con, st.lots)
        if qty <= 0:
            self.say(f"⚠️ {why}: size works out to 0 shares (risk too small for the price) - no trade."); return
        if self.cfg.get("group_wait_s"):
            time.sleep(float(self.cfg["group_wait_s"]))       # the second bot of the group lets the first one take the signal
        if not self._lock_take():
            self.say(f"{why}: another bank-futures bot already holds this Bank Nifty signal - no trade (one at a time)."); return
        why_not = self._margin_ok(con, qty)
        if why_not:
            self._lock_free()
            self.say(f"⚠️ {why}: no trade in {con} - {why_not}. Add cash (or free margin) and the next level is traded."); return
        fill = self.br.execute(con, "BUY" if side > 0 else "SELL", qty, why)
        if fill is None:
            self._lock_free()
            left = int(getattr(self.br, "part_left", 0) or 0)
            if left:                              # 19 Dec 2026 (audit): a part fill that could not be undone - never left silently
                st.halted = True
                self.say(f"🚨 {why}: the order part-filled ({left} {con}) and could not be closed again - Angel holds {left} with NO stop. "
                         f"Close it in Angel now. Bot halted.")
                self.save(); return
            self.say(f"⚠️ {why}: order NOT filled — staying flat. Check Angel.")
            return
        st.pos, st.entry, st.entry_date, st.be_on = side, float(sys_px), str(self.today), False
        st.contract, st.qty = con, side * qty
        self._since_entry = (float(sys_px), float(sys_px)) if self.alt else (fill, fill)   # cash / proxy: the entry-day stop is watched on the signal futures
        st.trades.append(dict(EntryDate=str(self.today), Side="BUY" if side > 0 else "SELL", Entry=round(sys_px, 2),
                              Fill=fill, Contract=con, Qty=qty, Signal=why))
        stop = sys_px * (1 - side * self.cfg["day_sl_pct"] / 100)
        closemode = self.cfg.get("entry_day_sl", "intraday") == "close"
        self.say(f"✅ {'BOUGHT' if side > 0 else 'SOLD'} " + (f"{qty} {con}" if self.cash else f"{st.lots} lots {con}") + f" @ {fill:,.2f} (level {sys_px:,.2f}) — {why}. "
                 f"Entry-day SL {stop:,.2f}" + (" - checked near the close only" if closemode else ""))
        self.place_backstop(sys_px * (1 - side * self.cfg["max_sl_pct"] / 100) if closemode else stop)

    def exit_position(self, why, sys_px):
        """27 Nov 2026 (Amritpal: real money - be very accurate): SELL FIRST, cancel the resting backstop only after the exit has
        filled. If the backstop had already filled, book that instead of selling again; if both filled in the same moment, the
        extra is bought back at once. Sells only what Angel shows held (a hand square-off is never doubled into a short)."""
        st = self.st
        side = "SELL" if st.qty > 0 else "BUY"
        bs = self._order_state(st.backstop_id)
        if bs and bs["status"] == "complete" and bs["filled"] >= abs(st.qty):
            st.backstop_id = None
            self._book_exit(why + " (exchange stop filled first)", sys_px, bs["avg"] or sys_px)
            return
        qty = abs(st.qty)
        held = self._held(st.contract)
        if held is not None:
            held = held * (1 if st.qty > 0 else -1)                 # same direction as the bot's position, else 0
            qty = max(0, min(qty, held))
        if qty == 0:
            self.cancel_backstop()
            self.say(f"⚠️ {why}: Angel shows no {st.contract} position - nothing sold, backstop cancelled. Bot now FLAT.")
            self._book_exit(why + " (already flat in Angel)", sys_px, sys_px)
            return
        fill = self.br.execute(st.contract, side, qty, why, must_fill=True)
        if fill is None:
            st.halted = True
            self.say(f"🚨 EXIT {why} NOT FILLED for {st.contract} — the exchange stop is still in place. Bot halted, close it in Angel!")
            self.save()
            return
        self._drop_backstop_after_exit(st.contract, side)
        self._book_exit(why, sys_px, fill)

    def _book_exit(self, why, sys_px, fill):
        st = self.st
        sign = 1 if st.qty > 0 else -1
        pts_sys = (sys_px - st.entry) * sign
        last = st.trades[-1] if st.trades else {}
        last.update(ExitDate=str(self.today), Exit=round(sys_px, 2), ExitFill=fill, Reason=why,
                    Points=round(pts_sys, 2), PnL_fill=round((fill - last.get("Fill", st.entry)) * sign * abs(st.qty), 0))
        self.say(f"⏹ Exit {st.contract} @ {fill:,.2f} ({why}). System points {pts_sys:+,.1f}, "
                 f"fill P&L ₹{last['PnL_fill']:,.0f}")
        st.pos, st.qty, st.contract, st.be_on = 0, 0, None, False
        if not self.st.pos:
            self.save(); self._lock_free()

    def _order_state(self, oid):
        if not oid or str(oid).startswith(("DRY", "BS")) or not hasattr(self.br, "order"):
            return None
        try:
            return self.br.order(oid)
        except Exception as e:  # noqa: BLE001
            self.log(f"order status {oid} failed: {e}")
            return None

    def _held(self, con):
        """signed qty Angel holds in this contract, or None when it can't be read (dry run / API error)."""
        if getattr(self.br, "dry", True) or not hasattr(self.br, "net_qty"):
            return None
        try:
            return int(self.br.net_qty().get(con, 0))
        except Exception as e:  # noqa: BLE001
            self.log(f"positions read failed: {e}")
            return None

    def _drop_backstop_after_exit(self, con, exit_side):
        """after the bot's own exit filled: cancel the backstop; if it filled too, buy / sell the extra straight back."""
        oid = self.st.backstop_id
        self.cancel_backstop()
        if not oid or getattr(self.br, "dry", True):
            return
        time.sleep(1)
        o = self._order_state(oid)
        if o and o["filled"] > 0:
            back = "BUY" if exit_side == "SELL" else "SELL"
            px = self.br.execute(con, back, o["filled"], "Undo double fill", must_fill=True)
            self.say(f"🚨 The exchange stop ALSO filled ({o['filled']} @ {o['avg']:,.2f}) as the bot exited - "
                     + (f"{back} {o['filled']} placed back @ {px:,.2f}. Check Angel shows no {con} position." if px is not None
                        else f"{back} {o['filled']} to undo it FAILED - close the extra {con} position in Angel NOW!"))

    def day_backstop(self):
        """11 Dec 2026: the exchange stop on the entry day. 'intraday' mode = the 1% entry-day stop itself; 'close' mode (crude, after the
        hourly-order test) = only the max stop rests at the exchange, the 1% stop is checked by the bot near the close."""
        st, c = self.st, self.cfg
        if not self.entered_today:
            return None
        pct = c["day_sl_pct"] if c.get("entry_day_sl", "intraday") == "intraday" else c["max_sl_pct"]
        return st.entry * (1 - st.pos * pct / 100)

    def place_backstop(self, stop=None):
        """resting exchange stop just beyond the bot stop (protection if the bot dies). 27 Nov 2026: an existing stop is MODIFIED
        (no moment without one); if that fails the new one is placed first and the old one cancelled after."""
        st, c = self.st, self.cfg
        if st.pos == 0:
            return
        stop = stop if stop is not None else self.plan["prot"]
        if stop is None:
            return
        k = c["backstop_pct"] / 100
        trig = stop * (1 - k) if st.pos > 0 else stop * (1 + k)
        if self.alt:
            try:
                trig = self.to_cash(trig, st.contract)
            except Exception as e:  # noqa: BLE001
                self.say(f"⚠️ Could not price the exchange stop in {st.contract} ({e}) - the bot still watches its stop while it runs.")
                return
        side = "SELL" if st.pos > 0 else "BUY"
        old = st.backstop_id
        if old and hasattr(self.br, "modify_stop"):
            o = self._order_state(old)
            if o is None or o["status"] not in ("complete", "cancelled", "rejected"):
                try:
                    if self.br.modify_stop(old, st.contract, side, abs(st.qty), trig):
                        self.log(f"backstop {old} moved to trigger {trig:,.2f}")
                        self.save()
                        return
                except Exception as e:  # noqa: BLE001
                    self.log(f"backstop modify failed: {e}")
        new = self.br.stop_limit(st.contract, side, abs(st.qty), trig)
        if not new:
            why = getattr(self.br, "last_reject", None)
            self.say(f"⚠️ New exchange stop at {trig:,.2f} was refused by Angel" + (f" ({why})" if why else "") + " - "
                     + ("the old one stays in place." if old and (self._order_state(old) or {}).get("status") not in ("rejected", "cancelled") else
                        "NO exchange stop on Angel; the bot still watches its stop while it runs. Place an SL in Angel."))
            self.save()
            return
        if old:
            self.br.cancel(old)
        st.backstop_id = new
        self.log(f"backstop {new} trigger {trig:,.2f}")
        self.save()

    def cancel_backstop(self):
        if self.st.backstop_id:
            self.br.cancel(self.st.backstop_id)
            self.st.backstop_id = None

    # ---- late in the day
    def before_close(self, q):
        """15:20 IST: entry-day stop on the close (backtest-style mode), pre-event exit."""
        st, c = self.st, self.cfg
        if st.pos != 0 and self.event_eve and not getattr(self, "_event_done", False):
            self._event_done = True
            if (q["ltp"] - st.entry) * st.pos > 0:
                self.exit_position("Pre-event profit booking", q["ltp"])
                self.done_for_day = True
                self.save()
                return
        if st.pos != 0 and self.entered_today and c["entry_day_sl"] == "close" and not self.close_checked:
            self.close_checked = True
            stop = st.entry * (1 - st.pos * c["day_sl_pct"] / 100)
            if (st.pos > 0 and q["ltp"] <= stop) or (st.pos < 0 and q["ltp"] >= stop):
                self.exit_position("Entry-day SL (close)", stop)
                self.save()

    def roll(self):
        st = self.st
        rd = int(self.cfg.get("roll_days") or 0)        # MCX: roll rd days before expiry (NFO: on expiry day)
        if self.rolled or st.pos == 0 or self.br.expiry(st.contract) - timedelta(days=rd) > self.today:
            return
        self.rolled = True
        new = self.br.next_contract(st.contract)
        side = "BUY" if st.qty > 0 else "SELL"
        out_side = "SELL" if st.qty > 0 else "BUY"
        out = self.br.execute(st.contract, out_side, abs(st.qty), "Roll out", must_fill=True)   # old contract's stop stays until this fills
        if out is None:
            st.halted = True
            self.say("🚨 Rollover exit failed — the old contract's exchange stop is still in place. Bot halted, check Angel!")
            self.save()
            return
        self._drop_backstop_after_exit(st.contract, out_side)
        qty = self.lots_qty(new, st.lots)
        inn = self.br.execute(new, side, qty, "Roll in", must_fill=True)
        if inn is None:
            st.halted = True
            st.pos, st.qty, st.contract = 0, 0, None
            self.say("🚨 Rolled OUT but roll-in failed — you are FLAT, bot halted. Check Angel!")
            self.save()
            return
        if st.trades:
            st.trades[-1].setdefault("Rolls", []).append(dict(date=str(self.today), out=out, inn=inn, to=new))
        st.contract, st.qty = new, (1 if side == "BUY" else -1) * qty
        self.say(f"🔁 Rolled {side} {st.lots} lots into {new} (out {out:,.2f}, in {inn:,.2f})")
        self.place_backstop(self.day_backstop())
        self.save()

    # ---- after the close
    def end_of_day(self, bar: dict):
        """bar = today's OHLC of the reference contract. Updates breakeven, appends history."""
        st, c = self.st, self.cfg
        if st.pos != 0 and not self.entered_today:
            fav = (bar["High"] - st.entry) / st.entry * 100 if st.pos > 0 else (st.entry - bar["Low"]) / st.entry * 100
            if c["be_pct"] and fav >= c["be_pct"] and not st.be_on:
                st.be_on = True
                self.say(f"Breakeven armed: stop moves to entry {st.entry:,.2f} from tomorrow.")
        row = pd.DataFrame([bar], index=[pd.Timestamp(self.today)])
        self.hist = pd.concat([self.hist[self.hist.index < pd.Timestamp(self.today)], row[["Open", "High", "Low", "Close"]]])
        self.save()
        return self.hist
