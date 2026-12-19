"""Turtle 20/10 on MCX futures, live on Angel (19 Nov 2026, Amritpal: "natural gas ... push to live").

Rules (as tools/turtle_watch.py, long only): buy-stop one tick above the highest high of the last 20 completed days; N = ATR(20),
Wilder; fixed stop = entry - 2N; trailing stop = lowest low of the last 10 completed days; exit at the first hit. No target, no adds.
Uses the REAL MCX contract from Angel (nearest expiry at least 5 days away for a new entry), not the NYMEX x USD/INR estimate.

Orders (SEBI 2026: limit / stop-limit only), product CARRYFORWARD (NRML), DAY validity, so they are re-placed every MCX morning:
  flat  : STOPLOSS_LIMIT BUY, trigger = 20-day high + 1 tick, limit 0.5% above. If the price already trades above the trigger,
          a marketable LIMIT buy 0.3% above the last price instead (the rule fills at max(open, 20-day high)).
  filled: within ~1 minute a STOPLOSS_LIMIT SELL at max(entry - 2N, 10-day low), limit 1% below; re-placed each morning at the new
          trail. If the price is already below the stop, a marketable LIMIT sell.
  expiry: 3 days before the contract expires an alert asks to roll by hand (no automatic roll).
Quantity sent to Angel = lots x Angel's own lot size for the contract (scrip master), so it follows Angel's convention.
Dry run (default): computes and shows the orders it WOULD place; nothing is sent. Live needs the app password + typing LIVE.
Each market is armed separately from the app (Turtle row -> Push to Live), with its number of lots."""
import json
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
# 3 Dec 2026 (Amritpal: "it should automatically choose where it's at or near trigger"; "1 percent on 20 lacs"; max 3 open):
# auto-pick watches one commodity at a time in each group, sizes it at RISK = 1% of Rs 20 L per trade (risk per lot = 2N x the
# contract's Rs per price point) on whichever contract size gives the risk closest to it (at most 20 lots), and arms it once the
# price is within NEAR (3%) under its 20-day-high trigger - so the stop-limit buy sits on Angel only when a breakout is close.
# An auto-armed market that falls back more than 2 x NEAR is disarmed (its buy cancelled). Never chases: a market already more
# than 0.5% above its trigger is skipped. Positions + armed markets never exceed MAX_OPEN.
GROUPS = {"GOLD": ["GOLDM", "GOLDGUINEA", "GOLDPETAL"], "SILVER": ["SILVERM", "SILVERMIC"], "CRUDE": ["CRUDEOILM"],
          "NATGAS": ["NATGASMINI"], "ALUMINIUM": ["ALUMINI"], "COPPER": ["COPPER"]}
MULT = {"GOLDM": 10, "GOLDGUINEA": 1, "GOLDPETAL": 1, "SILVERM": 5, "SILVERMIC": 1, "CRUDEOILM": 10, "NATGASMINI": 250, "ALUMINI": 1000, "COPPER": 2500}
AUTO_DEF = dict(on=False, capital=2_000_000, risk_pct=1.0, max_open=3, near_pct=3.0)


def pick_size(budget, opts):
    """opts: [(name, risk per lot)] -> (name, lots, risk) with the total risk closest to the budget without going over (<= 20 lots);
    a tie goes to fewer lots. None if even one lot of the smallest contract is over the budget."""
    best = None
    for nm, rl in opts:
        if not rl or rl <= 0:
            continue
        lots = min(20, int(budget // rl))
        if lots < 1:
            continue
        tot = lots * rl
        if best is None or tot > best[2] + 1e-6 or (abs(tot - best[2]) <= 1e-6 and lots < best[1]):
            best = (nm, lots, round(tot))
    return best


def now_ist():
    return datetime.now(IST)


def rnd(v, tick):
    return round(round(v / tick) * tick, 2)


def in_band(b, side, price, trig, tick, prev_close=None):
    """3 Dec 2026 (GOLDPETAL backstop rejected: a limit 1% beyond the trigger fell outside MCX's daily price band): keep a stop-limit's
    limit inside today's band (Angel's circuits; else 2.8% of the last close), never on the wrong side of the trigger."""
    if not b and prev_close:
        b = (prev_close * 0.972, prev_close * 1.028)
    if b:
        price = min(price, b[1] - tick) if side == "BUY" else max(price, b[0] + tick)
    price = max(price, trig) if side == "BUY" else min(price, trig)
    return rnd(price, tick)


class TurtleMCX:
    def __init__(self, broker, data_dir, log=lambda ev, **kw: None, alert=None):
        self.b, self.log = broker, log
        self.alert = alert or (lambda text, key=None: None)
        self.sp = os.path.join(data_dir, "turtle_mcx.json")
        self.st = self._load()
        self.lock = threading.Lock(); self.thread = None; self.last_run = None; self.last_error = None

    def _load(self):
        try:
            return json.load(open(self.sp))
        except Exception:  # noqa: BLE001
            return dict(live=False, armed={}, pos={}, orders={}, hist=[], notes=[], plan={})

    def _save(self):
        json.dump(self.st, open(self.sp + ".tmp", "w")); os.replace(self.sp + ".tmp", self.sp)

    def note(self, txt):
        self.st.setdefault("notes", []).append(f"{now_ist():%d %b %H:%M} {txt}"); self.st["notes"] = self.st["notes"][-40:]
        self.log("turtle_mcx", note=txt)

    # ------------------------------------------------------------------ app
    def set_live(self, on):
        with self.lock:
            self.st["live"] = bool(on); self.note(f"mode: {'LIVE orders' if on else 'dry run'}")
            if on:   # 19 Nov 2026 bug: a buy planned in dry run earlier the same day blocked the live order until the next day
                for name, o in self.st.get("orders", {}).items():
                    if name not in self.st.get("pos", {}) and not o.get("entry_oid") and not o.get("stop_oid"):
                        o.pop("entry_day", None)
            self._save()

    def arm(self, name, lots, on=True, mult=None):
        name = name.upper().replace("MCX:", "")
        with self.lock:
            if on:
                self.st.setdefault("armed", {})[name] = dict(lots=max(1, int(lots)), mult=mult, at=now_ist().isoformat(timespec="minutes"))
                self.note(f"{name}: armed, {max(1, int(lots))} lot(s)")
            else:
                self.st.get("armed", {}).pop(name, None); self.note(f"{name}: disarmed (an open position is still managed)")
                o = self.st.get("orders", {}).get(name, {})
                if o.get("entry_oid") and self.st["live"] and name not in self.st.get("pos", {}):
                    try:
                        self.b.cancel_order(o["entry_oid"], "STOPLOSS")
                    except Exception:  # noqa: BLE001
                        pass
                    self.st["orders"].pop(name, None)
            self._save()
        threading.Thread(target=self.run_once, daemon=True).start()

    def kill_clear(self, prices=None, why="kill switch"):
        """3 Dec 2026 (kill switch / square off bot positions): the app has sent the square-off itself - book each open Turtle position
        at the given price (else its entry), drop its orders, disarm every market and go to dry run, so nothing re-places a stop on a
        now-flat account. -> list of closed names."""
        out = []
        with self.lock:
            for name, pos in list(self.st.get("pos", {}).items()):
                px = (prices or {}).get(pos["contract"]["tsym"]) or pos["entry"]
                self._closed(name, pos, float(px), why); out.append(name)
            self.st["orders"] = {}; self.st["armed"] = {}; self.st["live"] = False
            self.st["auto"] = dict(AUTO_DEF, **(self.st.get("auto") or {}), on=False)
            self.note(f"{why}: positions booked {out or 'none'}, all markets disarmed, dry run")
            self._save()
        return out

    def status(self):
        return dict(auto=dict(AUTO_DEF, **(self.st.get("auto") or {})), auto_view=self.st.get("auto_view"), live=self.st.get("live", False), armed=self.st.get("armed", {}), pos=self.st.get("pos", {}), orders=self.st.get("orders", {}),
                    plan=self.st.get("plan", {}), hist=self.st.get("hist", [])[-20:], notes=self.st.get("notes", [])[-15:],
                    last_run=self.last_run, last_error=self.last_error)

    # ------------------------------------------------------------------ loop
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._loop, daemon=True); self.thread.start()

    def _loop(self):
        while True:
            t = now_ist()
            if t.weekday() < 5 and (9, 1) <= (t.hour, t.minute) <= (23, 25) and (self.st.get("armed") or self.st.get("pos") or (self.st.get("auto") or {}).get("on")):
                try:
                    self.run_once()
                except Exception as ex:  # noqa: BLE001
                    self.last_error = f"{now_ist():%H:%M} {str(ex)[:200]}"; self.log("turtle_mcx_error", error=str(ex)[:200])
            time.sleep(60)

    def levels(self, name, contract):
        """20-day high, N (ATR 20, Wilder), 10-day low from the contract's completed daily candles."""
        C = [x for x in self.b.candles_ex("MCX", contract["token"], 90) if x[0] < str(now_ist().date())]
        if len(C) < 25:
            raise RuntimeError(f"{name}: only {len(C)} daily candles from Angel")
        tr = [C[0][2] - C[0][3]] + [max(C[i][2] - C[i][3], abs(C[i][2] - C[i - 1][4]), abs(C[i][3] - C[i - 1][4])) for i in range(1, len(C))]
        N = sum(tr[:20]) / 20
        for x in tr[20:]:
            N = N + (x - N) / 20
        return dict(hh20=max(x[2] for x in C[-20:]), ll10=min(x[3] for x in C[-10:]), N=N, last_close=C[-1][4], last_day=C[-1][0])

    def run_once(self):
        with self.lock:
            self.last_run = now_ist().strftime("%H:%M:%S")
            day = str(now_ist().date()); live = self.st.get("live", False)
            try:
                self.auto_pick(day)
            except Exception as ex:  # noqa: BLE001
                self.last_error = f"{now_ist():%H:%M} auto-pick: {str(ex)[:160]}"
            names = set(self.st.get("armed", {})) | set(self.st.get("pos", {}))
            om = None
            if any(o.get("entry_oid") or o.get("stop_oid") for o in self.st.get("orders", {}).values()):
                om = self.b.order_map()
            # 19 Dec 2026 (audit): Angel's own positions, so a position sold / rolled by hand is noticed (None = could not be read)
            self._held = None
            if live and self.st.get("pos"):
                try:
                    self._held = {str(p_.get("tsym")): int(p_.get("netqty") or 0) for p_ in (self.b.fo_positions() or [])}
                except Exception:  # noqa: BLE001
                    self._held = None
            for name in sorted(names):
                try:
                    self._one(name, day, live, om)
                except Exception as ex:  # noqa: BLE001
                    self.last_error = f"{now_ist():%H:%M} {name}: {str(ex)[:160]}"
                    self.alert(f"Turtle MCX {name}: {str(ex)[:140]}", key=f"tmcx:err:{name}:{day}")
            self._save()

    def set_auto(self, on=None, **cfg):
        with self.lock:
            A = dict(AUTO_DEF, **(self.st.get("auto") or {}))
            for k in ("capital", "risk_pct", "max_open", "near_pct"):
                if cfg.get(k) is not None:
                    A[k] = float(cfg[k]) if k != "max_open" else int(cfg[k])
            if on is not None:
                A["on"] = bool(on)
                if not on:                                   # auto-pick off: its armed markets go too (positions stay managed)
                    for nm in [k for k, a in self.st.get("armed", {}).items() if a.get("auto")]:
                        self._disarm(nm)
            self.st["auto"] = A; self._ap_t = 0
            self.note(f"auto-pick {'ON' if A['on'] else 'OFF'}: {A['risk_pct']:g}% of Rs {A['capital']:,.0f} a trade, max {A['max_open']} open, arm within {A['near_pct']:g}%")
            self._save()
        threading.Thread(target=self.run_once, daemon=True).start()

    def _disarm(self, name):
        self.st.get("armed", {}).pop(name, None)
        o = self.st.get("orders", {}).get(name, {})
        if o.get("entry_oid") and self.st.get("live") and name not in self.st.get("pos", {}):
            try:
                self.b.cancel_order(o["entry_oid"], "STOPLOSS")
            except Exception:  # noqa: BLE001
                pass
        if name not in self.st.get("pos", {}):
            self.st.get("orders", {}).pop(name, None)

    def auto_pick(self, day):
        A = dict(AUTO_DEF, **(self.st.get("auto") or {}))
        if not A.get("on") or time.time() - getattr(self, "_ap_t", 0) < 300:
            return
        self._ap_t = time.time(); near = A["near_pct"] / 100; budget = A["capital"] * A["risk_pct"] / 100
        pos = self.st.setdefault("pos", {}); armed = self.st.setdefault("armed", {})
        C = self.st.setdefault("auto_c", {})
        if C.get("day") != day:
            C.clear(); C["day"] = day
        def info(nm):                                        # contract + levels, once a day per contract
            if nm not in C:
                c = self.b.fut_info("MCX", nm, now_ist().date() + timedelta(days=5))
                if not c:
                    C[nm] = None
                else:
                    lv = self.levels(nm, c)
                    C[nm] = dict(c=dict(token=c["token"], tsym=c["tsym"], tick=c["tick"]), N=lv["N"], trigger=rnd(lv["hh20"] + c["tick"], c["tick"]))
            return C[nm]
        view = []
        for nm, a in list(armed.items()):                  # an auto-armed market that fell well back: disarm
            if a.get("auto") and nm not in pos:
                I = info(nm)
                if I:
                    ltp = self.b.ltp_ex("MCX", I["c"]["tsym"], I["c"]["token"])
                    if ltp and ltp < I["trigger"] * (1 - 2 * near):
                        self._disarm(nm); self.note(f"{nm}: auto-pick disarmed - {ltp} fell {(1 - ltp / I['trigger']) * 100:.1f}% under the trigger")
        busy = {g for g, L in GROUPS.items() if any(n in pos or n in armed for n in L)}
        count = len(pos) + len([n for n in armed if n not in pos])
        cand = []
        for g, L in GROUPS.items():
            opts = []
            for nm in L:
                try:
                    I = info(nm)
                except Exception as ex:  # noqa: BLE001
                    view.append(dict(group=g, name=nm, state=f"no data: {str(ex)[:60]}")); continue
                if I:
                    opts.append((nm, 2 * I["N"] * MULT[nm]))
            b = pick_size(budget, opts)
            if not b:
                view.append(dict(group=g, state=f"skip: one lot risks more than Rs {budget:,.0f}" if opts else "no contract")); continue
            nm, lots, risk = b; I = C[nm]
            ltp = self.b.ltp_ex("MCX", I["c"]["tsym"], I["c"]["token"]) or 0
            gap = (I["trigger"] / ltp - 1) * 100 if ltp else None
            st = "in trade / armed" if g in busy else "near" if gap is not None and -0.5 <= gap <= A["near_pct"] else "ran past - skip" if gap is not None and gap < -0.5 else "waiting"
            view.append(dict(group=g, name=nm, lots=lots, risk=risk, trigger=I["trigger"], ltp=ltp, gap=round(gap, 2) if gap is not None else None, state=st))
            if st == "near":
                cand.append((gap, nm, lots))
        for gap, nm, lots in sorted(cand):
            if count >= A["max_open"]:
                for v in view:
                    if v.get("name") == nm:
                        v["state"] = f"near - waiting, {A['max_open']} already open/armed"
                continue
            armed[nm] = dict(lots=lots, mult=MULT[nm], auto=True, at=now_ist().isoformat(timespec="minutes"))
            count += 1
            self.note(f"{nm}: auto-pick armed {lots} lot(s) - {gap:.1f}% under its trigger, risk about Rs {lots * 2 * C[nm]['N'] * MULT[nm]:,.0f}")
            for v in view:
                if v.get("name") == nm:
                    v["state"] = "armed"
        self.st["auto_view"] = dict(at=now_ist().strftime("%H:%M"), budget=round(budget), rows=view)

    def _contract(self, name, pos):
        if pos:
            return pos["contract"]
        info = self.b.fut_info("MCX", name, now_ist().date() + timedelta(days=5))
        if not info:
            raise RuntimeError(f"no MCX futures contract found for {name}")
        return info

    def _one(self, name, day, live, om):
        pos = self.st.setdefault("pos", {}).get(name); arm = self.st.get("armed", {}).get(name)
        o = self.st.setdefault("orders", {}).setdefault(name, {})
        c = self._contract(name, pos)
        L = self.st.setdefault("plan", {}).get(name)
        if not L or L.get("day") != day or L.get("token") != c["token"]:
            lv = self.levels(name, c)
            L = dict(day=day, token=c["token"], tsym=c["tsym"], expiry=str(c["expiry"]), lotsize=c["lotsize"], tick=c["tick"], **lv)
            L["trigger"] = rnd(lv["hh20"] + c["tick"], c["tick"])
            self.st["plan"][name] = L
        tick = c["tick"]
        if pos:            # ---------------- a REAL position (only live fills create one): its stop is kept on Angel in any mode
            stop = max(pos["fixed"], L["ll10"])
            pos["stop"] = rnd(stop, tick)
            if o.get("stop_oid") and om:
                s = om.get(o["stop_oid"]) or {}
                if str(s.get("status", "")).lower() == "complete":
                    px = float(s.get("avg") or stop)
                    self._closed(name, pos, px, "stop / 10-day low"); return
                if str(s.get("status", "")).lower() == "open" and o.get("stop_day") == day and time.time() - o.get("chase_at", 0) >= 55:
                    # 19 Dec 2026 (audit): the stop triggered (or a sell is working) but has not filled and the price is under it -
                    # re-price it every minute until it fills (it used to wait, unsold, until the next morning)
                    ltp = self.b.ltp_ex("MCX", c["tsym"], c["token"])
                    if ltp and ltp <= pos["stop"]:
                        try:
                            self.b.cancel_order(o["stop_oid"], "STOPLOSS" if o.get("stop_trig") else "NORMAL")
                        except Exception:  # noqa: BLE001
                            pass
                        s2 = (self.b.order_map() or {}).get(o["stop_oid"]) or {}
                        if str(s2.get("status", "")).lower() == "complete":
                            self._closed(name, pos, float(s2.get("avg") or ltp), "stop / 10-day low"); return
                        f2 = int(s2.get("filled") or 0)
                        if 0 < f2 < pos["qty"]:
                            pos["qty"] -= f2
                        oid = self.b.fut_order("MCX", c["tsym"], c["token"], "SELL", pos["qty"], rnd(ltp * 0.995, tick), tick=tick)
                        o.update(stop_oid=oid, stop_day=day, stop_px=pos["stop"], stop_trig=False, chase_at=time.time(), chase_n=o.get("chase_n", 0) + 1)
                        self.note(f"{name}: stop not filled, price {ltp} under {pos['stop']} - sell re-priced to {rnd(ltp * 0.995, tick)}")
                        self.alert(f"Turtle MCX {name}: the stop at {pos['stop']} triggered but did not fill (price {ltp}) - re-pricing the sell every minute",
                                   key=f"tmcx:chase:{name}:{day}")
                        return
                if str(s.get("status", "")).lower() in ("rejected", "cancelled") and o.get("stop_day") == day and o.get("rej_oid") != o["stop_oid"]:
                    # 3 Dec 2026: Angel refused the stop - say why, and place it again once (inside the price band).
                    # 11 Dec 2026: count each refused order ONCE (the same refused order was counted every minute -> an alert a minute), and when
                    # the stop sits outside today's circuit band the bot watches the price itself and sells if it reaches the stop.
                    o["rej_oid"] = o["stop_oid"]
                    if o.get("stop_rej_day") != day:
                        o["stop_rej"] = 0; o["stop_rej_day"] = day
                    o["stop_rej"] = o.get("stop_rej", 0) + 1; o["angel_text"] = str(s.get("text") or "")[:140]
                    band = "circuit" in o["angel_text"].lower() or "price band" in o["angel_text"].lower()
                    if band:
                        o["srv_stop"] = day
                    self.alert(f"Turtle MCX {name}: Angel {s.get('status')} the stop order ({o['angel_text'][:90]}). "
                               + ("Placing it again." if o["stop_rej"] <= 1 else
                                  (f"The stop {pos['stop']} is outside today's price band, so Angel won't hold it: the bot watches the price every minute and "
                                   f"sells {pos['qty']} {c['tsym']} if it trades at or below {pos['stop']}; it places the Angel stop again next session."
                                   if band else f"NO stop on Angel - place SELL {pos['qty']} {c['tsym']} SL at {pos['stop']} yourself.")),
                               key=f"tmcx:stoprej:{name}:{day}:{min(o['stop_rej'], 2)}")
                    if o["stop_rej"] <= 1:
                        o["stop_day"] = None
            held = getattr(self, "_held", None)
            if held is not None and live:                         # 19 Dec 2026 (audit): what Angel really holds in this contract
                h = held.get(str(c["tsym"]), 0)
                if h <= 0:
                    o["gone"] = o.get("gone", 0) + 1
                    if o["gone"] < 2:
                        return                                    # first sighting: wait a minute (not an API blip)
                    if o.get("stop_oid"):
                        try:
                            self.b.cancel_order(o["stop_oid"], "STOPLOSS" if o.get("stop_trig", True) else "NORMAL")
                        except Exception:  # noqa: BLE001
                            pass
                    px = self.b.ltp_ex("MCX", c["tsym"], c["token"]) or pos.get("stop") or pos["entry"]
                    self.alert(f"Turtle MCX {name}: Angel no longer holds {c['tsym']} (sold or rolled by hand) - its stop order is cancelled and the "
                               f"bot stands flat. If you rolled it, the new contract is yours to manage.", key=f"tmcx:gone:{name}:{day}")
                    self._closed(name, pos, px, "no longer held on Angel (sold / rolled by hand)"); return
                o.pop("gone", None)
                if h < pos["qty"]:
                    self.note(f"{name}: Angel holds {h}, the bot expected {pos['qty']} - the bot now manages {h}")
                    pos["qty"] = h; o["stop_px"] = None           # the stop is re-placed for the real quantity below
            if o.get("srv_stop") == day and not o.get("srv_sold"):
                ltp = self.b.ltp_ex("MCX", c["tsym"], c["token"])
                if ltp and ltp <= pos["stop"]:
                    oid = self.b.fut_order("MCX", c["tsym"], c["token"], "SELL", pos["qty"], rnd(ltp * 0.995, tick), tick=tick)
                    o.update(stop_oid=oid, srv_sold=day, rej_oid=None); self.note(f"{name}: price {ltp} reached the stop {pos['stop']} - limit sell sent (bot-watched stop)")
                    self.alert(f"Turtle MCX {name}: price {ltp} reached the stop {pos['stop']} - limit sell sent on Angel (bot-watched stop)", key=f"tmcx:srvout:{name}:{day}")
                    return
            if o.get("srv_sold") and o.get("srv_sold") != day:
                o.pop("srv_sold", None)
            dte = (date.fromisoformat(str(c["expiry"])[:10]) - now_ist().date()).days
            if dte <= 3:
                self.alert(f"Turtle MCX {name}: {c['tsym']} expires in {dte} day(s). Roll it by hand: sell this contract, buy the next one, "
                           f"and set its stop at {pos['stop']}.", key=f"tmcx:roll:{name}:{day}")
            if o.get("stop_day") != day or abs((o.get("stop_px") or 0) - pos["stop"]) > tick / 2:
                if o.get("stop_oid") and o.get("stop_day") == day:
                    try:
                        self.b.cancel_order(o["stop_oid"], "STOPLOSS")
                    except Exception:  # noqa: BLE001
                        pass
                ltp = self.b.ltp_ex("MCX", c["tsym"], c["token"]) or pos["stop"]
                if ltp <= pos["stop"]:                            # already through the stop: get out with a marketable limit
                    oid = self.b.fut_order("MCX", c["tsym"], c["token"], "SELL", pos["qty"], rnd(ltp * 0.995, tick), tick=tick)
                    o.update(stop_oid=oid, stop_day=day, stop_px=pos["stop"], stop_trig=False, chase_at=time.time()); self.note(f"{name}: below the stop {pos['stop']} - limit sell sent")
                    self.alert(f"Turtle MCX {name}: price {ltp} is below the stop {pos['stop']} - limit sell sent on Angel", key=f"tmcx:out:{name}:{day}")
                else:
                    lim = in_band(self.b.band_ex("MCX", c["token"]), "SELL", pos["stop"] * 0.99, pos["stop"], tick, L.get("last_close"))
                    oid = self.b.fut_order("MCX", c["tsym"], c["token"], "SELL", pos["qty"], lim, trigger=pos["stop"], tick=tick)
                    o.update(stop_oid=oid, stop_day=day, stop_px=pos["stop"], stop_trig=True, planned=f"SELL {pos['qty']} {c['tsym']} stop-limit, trigger {pos['stop']}")
                    self.note(f"{name}: stop on Angel at {pos['stop']} for {day}")
            return
        if not arm:                                               # ---------------- flat
            return
        qty = int(arm["lots"]) * int(c["lotsize"] or 1)
        if live and o.get("entry_oid") and om:
            e = om.get(o["entry_oid"]) or {}
            o["angel_status"] = e.get("status") or "not in Angel's order book"; o["angel_text"] = str(e.get("text") or "")[:140]   # 23 Nov 2026: shown on the card
            f_ = int(e.get("filled") or 0); st_e = str(e.get("status", "")).lower()
            if st_e != "complete" and 0 < f_ < qty:
                # 19 Dec 2026 (audit): part-filled buy - keep what filled (with its stop), cancel the rest; it used to be treated as
                # "not filled": no stop on the filled part and the full size ordered again the next day
                if st_e not in ("cancelled", "rejected"):
                    try:
                        self.b.cancel_order(o["entry_oid"], "STOPLOSS" if o.get("entry_trig") else "NORMAL")
                    except Exception:  # noqa: BLE001
                        pass
                    e = (self.b.order_map() or {}).get(o["entry_oid"]) or e; f_ = int(e.get("filled") or f_)
                qty = f_; st_e = "complete"
                arm = dict(arm, lots=max(1, f_ // int(c["lotsize"] or 1)))
                self.note(f"{name}: buy part-filled ({f_}) - kept that part, the rest is cancelled")
            if st_e == "complete":
                px = float(e.get("avg") or L["trigger"]); N = L["N"]
                pos = dict(contract=c, qty=qty, lots=arm["lots"], entry=px, N=N, fixed=rnd(px - 2 * N, tick), stop=rnd(max(px - 2 * N, L["ll10"]), tick),
                           at=now_ist().isoformat(timespec="minutes"), mult=arm.get("mult"))
                self.st["pos"][name] = pos; self.st["orders"][name] = {}
                self.note(f"{name}: BOUGHT {qty} {c['tsym']} at {px} on Angel; stop {pos['stop']}")
                self.alert(f"Turtle MCX {name}: bought {arm['lots']} lot(s) {c['tsym']} at {px}. Stop {pos['stop']} goes on Angel now.", key=f"tmcx:buy:{name}:{day}")
                return self._one(name, day, live, om)
            if str(e.get("status", "")).lower() in ("rejected", "cancelled") and o.get("entry_day") == day:
                if not o.get("rej_alert"):
                    o["rej_alert"] = True
                    self.alert(f"Turtle MCX {name}: Angel {e.get('status')} the buy order: {str(e.get('text') or '')[:100]}", key=f"tmcx:rej:{name}:{day}")
                return
        if o.get("entry_day") == day and (o.get("entry_oid") or not live):
            return
        ltp = self.b.ltp_ex("MCX", c["tsym"], c["token"]) if live else 0
        if live and ltp and ltp >= L["trigger"]:
            kind, price, trig = "LIMIT", rnd(ltp * 1.003, tick), None
        else:
            kind, trig = "STOPLOSS_LIMIT", L["trigger"]
            price = in_band(self.b.band_ex("MCX", c["token"]) if live else None, "BUY", L["trigger"] * 1.005, trig, tick, L.get("last_close"))
        txt = f"BUY {qty} {c['tsym']} ({arm['lots']} lot, Angel lot size {c['lotsize']}) {kind} {'trigger ' + str(trig) + ' ' if trig else ''}limit {price}"
        if not live:
            o.update(entry_day=day, entry_oid=None, planned=txt, risk_2N=round(2 * L["N"], 2)); return
        oid = self.b.fut_order("MCX", c["tsym"], c["token"], "BUY", qty, price, trigger=trig, tick=tick)
        o.update(entry_day=day, entry_oid=oid, planned=txt, rej_alert=False, entry_trig=bool(trig))
        self.note(f"{name}: {txt} - sent to Angel ({oid})")

    def _closed(self, name, pos, px, why):
        m = pos.get("mult") or 1
        pnl = round((px - pos["entry"]) * m * pos.get("lots", 1))
        self.st.setdefault("hist", []).append(dict(name=name, tsym=pos["contract"]["tsym"], token=pos["contract"].get("token"), stop=pos.get("stop"),
                                                   fixed=pos.get("fixed"), entry=pos["entry"], exit=px, lots=pos.get("lots"),
                                                   at=pos["at"], out=now_ist().isoformat(timespec="minutes"), why=why, pnl=pnl))
        self.st["pos"].pop(name, None); self.st["orders"].pop(name, None)
        self.note(f"{name}: SOLD at {px} ({why}), about Rs {pnl:,}")
        self.alert(f"Turtle MCX {name}: sold at {px} ({why}), about Rs {pnl:,}", key=f"tmcx:sell:{name}:{pos['at']}")
