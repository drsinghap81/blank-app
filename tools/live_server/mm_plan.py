"""US / ASX plan orders on moomoo, the Angel way (30 Nov 2026, Amritpal: "I need gtt same way" - "I mean as angel").

Before this, the Trade tab sent US/ASX picks through the plain order ticket (/api/mm/order): no plan checks, WATCH rows (not a signal
yet) went in as limit buys, nothing tracked the fill and no stop was placed. Now each plan row goes through the same rules as an Angel
plan buy (app.order / live_check / gtt_buy_upkeep / _protect):

BUY
  WATCH rows (waiting for a close) are refused - they are not a buy yet.
  Buy-stop rows (ATH_STOP, TF_STOP, VCP_STOP, PAT_STOP) still below the trigger -> a GTC STOP-LIMIT buy on moomoo (moomoo's GTT):
      trigger = the plan trigger, limit = trigger + 1%. It waits there any day until the price gets there. The server cancels it when
      the month changes (the trigger is that month's level), the row leaves the plan, the price falls to the plan stop, or the price
      sits more than CHASE above the trigger at two checks 20 minutes apart (it would only buy a dip, not the breakout).
      Already above the trigger (within CHASE) in market hours -> a capped limit now; further -> refused (missed).
  Other rows (ATH_BRK, TF_BRK, T921, RETEST...) -> DAY limit, capped at the plan close + CHASE; outside hours it is queued for the
      next open at the plan's limit. Not filled by that session's close -> cancelled.
  Refused when the price is at/below the plan stop, the value is above the cap or your cash, or the stock is already in the book.
AFTER THE FILL: a GTC STOP sell goes on at the protective level (plan stop for T921/RETEST/patterns/VCP; ATH/cup systems a safety
  net ATH_NET below the plan stop - their exit is the weekly close below the 30-week SMA, sold from the plan's exits). Refused -> alert.
DAILY STOP RAISE (pre-open, as Angel's trail()): Monthly ATH -> ATH_NET below the 30-week SMA; Trend 9/21 -> below the EMA 21; up only.
SELL (plan exits): the resting stop is cancelled, then a limit sell (1% under the price; outside hours 3% under the plan close, queued).
Every 2 minutes: fills, stop fills, positions sold in moomoo, and the buy-stop checks above. State: var/mm_plan.json."""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import mm_tb

STOP_KINDS = ("ATH_STOP", "TF_STOP", "VCP_STOP", "PAT_STOP")
AT_STOP = ("T921", "RETEST", "PATTERN", "PAT_STOP", "VCP", "VCP_STOP", "MY_GTT", "PR", "FLAG")
TERMINAL = mm_tb.TERMINAL
MMK = {"US": "US", "ASX": "AU"}                     # plan market -> moomoo market
TZ = {"US": ZoneInfo("America/New_York"), "ASX": ZoneInfo("Australia/Sydney")}
HOURS = {"US": ((9, 30), (16, 0)), "ASX": ((10, 0), (16, 0))}
TRAIL_AT = {"US": ((8, 30), (9, 29)), "ASX": ((9, 0), (9, 59))}     # the daily stop raise, before the open
TRAIL_SYS = ("Monthly ATH", "Trend 9/21")


class Refused(Exception):
    pass


class PlanOrders:
    def __init__(self, mm, data_dir, plan, quote, log, alert, live_on, chase=0.03, net=0.15, max_value=25000.0, now=None, candles=None):
        self.mm, self.plan, self.quote, self.log, self.alert, self.live_on = mm, plan, quote, log, alert, live_on
        self.candles = candles
        self.chase, self.net, self.max_value = chase, net, max_value
        self._now = now
        self.path = os.path.join(data_dir, "mm_plan.json"); self.lock = threading.Lock()
        try:
            self.st = json.load(open(self.path))
        except Exception:  # noqa: BLE001
            self.st = {}
        for mk in MMK:
            self.st.setdefault(mk, {})
        self.st.setdefault("done", []); self.st.setdefault("notes", [])

    # ------------------------------------------------------------------ helpers
    def now(self, mk):
        return self._now(mk) if self._now else datetime.now(TZ[mk])

    def _save(self):
        tmp = self.path + ".tmp"; json.dump(self.st, open(tmp, "w"), default=str); os.replace(tmp, self.path)

    def note(self, mk, txt):
        self.st["notes"].append(f"{self.now(mk):%d %b %H:%M} {mk} {txt}"); self.st["notes"] = self.st["notes"][-60:]

    def session(self, mk, n=None):
        """(trading day, open now?, after today's close?) with holidays / half days (mm_tb calendar)."""
        n = n or self.now(mk); d = n.date().isoformat(); m = MMK[mk]
        trading = n.weekday() < 5 and d not in mm_tb.HOLIDAYS.get(m, ())
        a, b = HOURS[mk]; b = mm_tb.EARLY_CLOSE.get(m, {}).get(d, b); hm = (n.hour, n.minute)
        return trading, trading and a <= hm < b, trading and hm >= b

    def next_session(self, mk, n=None):
        n = n or self.now(mk); trading, _o, after = self.session(mk, n)
        d = n.date()
        if trading and not after:
            return d.isoformat()
        for _ in range(10):
            d += timedelta(days=1)
            if d.weekday() < 5 and d.isoformat() not in mm_tb.HOLIDAYS.get(MMK[mk], ()):
                return d.isoformat()
        return d.isoformat()

    def protect(self, kind, stop):
        if not stop:
            return None
        return float(stop) if kind in AT_STOP else float(stop) * (1 - self.net)

    def _rows(self, mk):
        P = self.plan(mk) or {}
        buys = {}
        for k in ("top", "swing", "more"):
            for r in P.get(k) or []:
                if r.get("id"):
                    buys.setdefault(r["id"], r)
        return P, buys, list(P.get("exits") or [])

    def _ltp(self, sym, mk):
        try:
            v = self.quote(sym, mk)
            return float(v) if v else None
        except Exception:  # noqa: BLE001
            return None

    def _held(self, mk):
        return {p["sym"]: p["qty"] for p in self.mm.positions(MMK[mk]) if p["qty"] > 0}

    # ------------------------------------------------------------------ orders from the app
    def order(self, mk, pid, qty, confirm):
        with self.lock:
            try:
                return self._order(mk, pid, int(qty), confirm)
            finally:
                self._save()

    def _order(self, mk, pid, qty, confirm):
        if mk not in MMK:
            raise Refused("market must be US or ASX")
        P, buys, exits = self._rows(mk); m = MMK[mk]; n = self.now(mk); trading, open_now, _after = self.session(mk, n)
        B = self.st[mk]
        if pid in buys:
            r = buys[pid]; sym = r["symbol"].replace(".AX", ""); kind = r.get("kind")
            if kind == "WATCH" or r.get("order") is None or r.get("vol_skip"):
                raise Refused(f"{sym} is a watch row, not a buy yet: {r.get('note') or 'waiting for the confirming close'}")
            if sym in B:
                raise Refused(f"{sym} is already in the book ({B[sym]['state']})")
            if qty < 1:
                raise Refused("quantity must be at least 1")
            stop = float(r.get("stop") or 0); T = float(r.get("trigger") or 0); E = T or float(r["price"])
            if qty * E > self.max_value:
                raise Refused(f"order value {qty * E:,.0f} is above the cap {self.max_value:,.0f}")
            try:
                cash = float(self.mm.cash(m))
            except Exception:  # noqa: BLE001
                cash = None
            if cash is not None and qty * E > cash:
                raise Refused(f"order value {qty * E:,.0f} is above your cash {cash:,.0f}")
            ltp = self._ltp(sym, mk)
            if ltp and stop and ltp <= stop:
                raise Refused(f"the price {ltp:.2f} is at or below the plan stop {stop:.2f} - the setup is invalid")
            gtc = False
            if kind in STOP_KINDS and T:
                if not ltp or ltp < T:
                    otype, px, aux, gtc = "STOP_LIMIT", mm_tb.down(float(r.get("price") or T * 1.01), m), mm_tb.up(T, m), True
                    how = f"buy-stop (GTC) above {aux} limit {px}"
                elif ltp <= T * (1 + self.chase) and open_now:
                    otype, px, aux = "NORMAL", mm_tb.down(min(ltp * 1.01, T * (1 + self.chase)), m), None
                    how = f"triggered ({ltp:.2f} vs {T:.2f}) - limit {px} now"
                elif ltp <= T * (1 + self.chase):
                    raise Refused(f"already above its trigger {T:.2f} ({ltp:.2f}) - send it in market hours (it buys as a capped limit)")
                else:
                    raise Refused(f"{(ltp / T - 1) * 100:.1f}% above the trigger {T:.2f} - ran too far past the tested entry; skip")
            else:
                ref = float(r.get("ref") or r["price"])
                if ltp and ltp > ref * (1 + self.chase):
                    raise Refused(f"{(ltp / ref - 1) * 100:.1f}% above the plan close {ref:.2f} - more than {self.chase * 100:.0f}%; wait or skip")
                lim = min(ltp * 1.01, ref * (1 + self.chase)) if (open_now and ltp) else float(r["price"])
                otype, px, aux = "NORMAL", mm_tb.down(lim, m), None
                how = f"limit {px}" + ("" if open_now else " (queued for the next open)")
            if confirm.strip().upper() != f"BUY {qty} {sym}":
                raise Refused(f'confirm must be "BUY {qty} {sym}"')
            rec = dict(mk=mk, symbol=sym, qty=qty, row_kind=kind, how=how)
            if not self.live_on():
                self.log("mm_plan_dry", **rec)
                return dict(ok=True, sent=False, mode="DRY RUN", msg=f"Dry run: would place BUY {qty} {sym} {how}. Nothing sent.")
            try:
                oid = self.mm.place(sym, "BUY", qty, otype, px, aux=aux, tif="GTC" if gtc else "DAY", mk=m, remark="trenddesk-plan")
            except Exception as ex:  # noqa: BLE001
                self.log("mm_plan_rejected", error=str(ex)[:200], **rec)
                raise Refused(f"moomoo rejected {sym}: {str(ex)[:160]}")
            B[sym] = dict(state="pending", plan_id=pid, kind=kind, system=r.get("system"), stop=stop or None, trigger=T or None,
                          limit=px, qty=qty, oid=oid, gtc=gtc, month=n.strftime("%Y-%m"), placed=n.isoformat(timespec="minutes"),
                          session=None if gtc else self.next_session(mk, n), entry=E)
            self.log("mm_plan_order", order_id=oid, **rec); self.note(mk, f"{sym}: BUY {qty} {how} (order {oid})")
            lv = self.protect(kind, stop)
            return dict(ok=True, sent=True, mode="LIVE", order_id=oid,
                        msg=f"{sym}: {how} on moomoo. After the fill the server places the protective stop"
                            + (f" at {mm_tb.down(lv, m)}" if lv else "") + (". The server cancels it if the setup ends first." if gtc else "."))
        # SELL: a plan exit ("X-SYM" from the app, or the exit's own id)
        ex = next((e for e in exits if e.get("id") == pid or "X-" + str(e.get("symbol", "")).replace(".AX", "") == pid.replace(".AX", "")), None)
        if not ex:
            raise Refused("not in the current plan (the signal may have gone)")
        sym = ex["symbol"].replace(".AX", "")
        held = self._held(mk).get(sym, 0)
        if qty < 1 or qty > held:
            raise Refused(f"you hold {held:g} {sym} on moomoo")
        if confirm.strip().upper() != f"SELL {qty} {sym}":
            raise Refused(f'confirm must be "SELL {qty} {sym}"')
        ltp = self._ltp(sym, mk) if open_now else None
        ref = float(ex.get("ref") or ex.get("close") or ex.get("price") or 0)
        px = mm_tb.down(ltp * 0.99 if ltp else ref * 0.97, m)
        if not px:
            raise Refused("no price for the sell")
        if not self.live_on():
            return dict(ok=True, sent=False, mode="DRY RUN", msg=f"Dry run: would SELL {qty} {sym} limit {px}. Nothing sent.")
        e = B.get(sym)
        if e and e.get("stop_oid"):
            try:
                self.mm.cancel(e["stop_oid"], mk=m)
            except Exception as ex2:  # noqa: BLE001
                self.note(mk, f"{sym}: stop cancel failed ({str(ex2)[:60]})")
        try:
            oid = self.mm.place(sym, "SELL", qty, "NORMAL", px, tif="DAY", mk=m, remark="trenddesk-plan")
        except Exception as ex2:  # noqa: BLE001
            if e and e.get("stop_oid"):
                self._stop(mk, sym, e)                 # never leave it without the stop
            raise Refused(f"moomoo rejected the sell: {str(ex2)[:160]}")
        if e:
            e.update(state="exiting", exit_oid=oid, exit_qty=qty, why=ex.get("why") or "plan exit", stop_oid=None, exit_session=self.next_session(mk, n))
        self.log("mm_plan_sell", mk=mk, symbol=sym, qty=qty, price=px, order_id=oid); self.note(mk, f"{sym}: SELL {qty} limit {px} ({oid})")
        return dict(ok=True, sent=True, mode="LIVE", order_id=oid, msg=f"Sell {qty} {sym} limit {px} sent to moomoo" + ("" if open_now else " (queued for the open)") + ".")

    # ------------------------------------------------------------------ every 2 minutes
    def step(self):
        if not (getattr(self.mm, "enabled", False) and getattr(self.mm, "trade_on", False)):
            return
        with self.lock:
            for mk in MMK:
                if self.st[mk]:
                    try:
                        self._step(mk)
                    except Exception as ex:  # noqa: BLE001
                        self.note(mk, f"error: {str(ex)[:160]}")
            self._save()

    def _stop(self, mk, sym, e):
        m = MMK[mk]; lv = self.protect(e.get("kind"), e.get("stop"))
        if not lv or lv >= e["entry"] * 0.999:
            lv = e["entry"] * 0.9
        lv = mm_tb.down(lv, m); e["stop_px"] = lv
        try:
            e["stop_oid"] = self.mm.place(sym, "SELL", e["qty"], "STOP", lv, aux=lv, tif="GTC", mk=m, remark="trenddesk-plan"); e.pop("stop_err", None)
            return True
        except Exception as ex:  # noqa: BLE001
            e["stop_oid"] = None; e["stop_err"] = str(ex)[:120]; e["stop_tries"] = e.get("stop_tries", 0) + 1
            if e["stop_tries"] >= 2:
                self.alert(f"moomoo {sym}: protective stop at {lv} refused ({str(ex)[:80]}) - SET IT IN MOOMOO", key=f"mmplan:nostop:{sym}:{e.get('placed')}")
            return False

    def _close(self, mk, sym, e, px, why):
        n = self.now(mk)
        rec = dict(mk=mk, sym=sym, system=e.get("system"), entry=e.get("entry"), exit=round(float(px or 0), 4), qty=e.get("qty"),
                   filled=e.get("filled"), closed=n.date().isoformat(), why=why)
        if e.get("entry") and px:
            rec["pct"] = round((float(px) / e["entry"] - 1) * 100, 2)
        self.st["done"].append(rec); self.st["done"] = self.st["done"][-300:]; self.st[mk].pop(sym, None)
        self.note(mk, f"{sym}: closed ({why}) at {px}")
        self.alert(f"moomoo {sym}: closed - {why}" + (f" at {float(px):.2f} ({rec.get('pct', 0):+.1f}%)" if px else ""), key=f"mmplan:closed:{sym}:{n.date()}")

    # ------------------------------------------------------------------ daily stop raise (as Angel's trail(), 30 Nov 2026)
    def _trail(self, mk, n):
        """Monthly ATH: stop = net below the 30-week SMA of completed weekly closes; Trend 9/21: net below the daily EMA 21. Only ever
        up, never within 3% of the last close. The systems still EXIT on closes (plan exits); this stop is the crash guard."""
        m = MMK[mk]; today = n.date()
        for sym, e in self.st[mk].items():
            if e.get("state") != "open" or e.get("system") not in TRAIL_SYS or not e.get("stop_oid"):
                continue
            try:
                C = [(date.fromisoformat(d), float(c)) for d, c in self.candles(sym, mk) if c]
                C = [x for x in C if x[0] < today]
                if e["system"] == "Monthly ATH":
                    wk = {}
                    for d, c in C:
                        wk[d + timedelta(days=(4 - d.weekday()) % 7)] = c
                    ends = sorted(k for k in wk if k < today)
                    lvl = sum(wk[k] for k in ends[-30:]) / 30 if len(ends) >= 30 else None; name = "30-week SMA"
                else:
                    lvl = None; name = "EMA 21"
                    if len(C) >= 60:
                        a = 2 / 22; lvl = C[0][1]
                        for _d, c in C[1:]:
                            lvl = a * c + (1 - a) * lvl
                if not lvl:
                    continue
                cur = float(e.get("stop_px") or 0); last = C[-1][1]; guard = mm_tb.down(lvl * (1 - self.net), m)
                if guard <= cur * 1.002 or guard >= last * 0.97:
                    continue
                if not self.live_on():
                    self.note(mk, f"{sym}: DRY RUN - would raise the stop {cur} -> {guard} ({name} {lvl:.2f})"); continue
                try:
                    self.mm.modify(e["stop_oid"], e["qty"], guard, aux=guard, mk=m)
                except Exception as ex:  # noqa: BLE001
                    self.note(mk, f"{sym}: stop modify refused ({str(ex)[:60]}) - placing a new one")
                    try:
                        new = self.mm.place(sym, "SELL", e["qty"], "STOP", guard, aux=guard, tif="GTC", mk=m, remark="trenddesk-plan")
                    except Exception as ex2:  # noqa: BLE001
                        self.note(mk, f"{sym}: new stop refused ({str(ex2)[:60]}) - the old one stays at {cur}"); continue
                    try:
                        self.mm.cancel(e["stop_oid"], mk=m)
                    except Exception:  # noqa: BLE001
                        pass
                    e["stop_oid"] = new
                e.setdefault("stop_log", []).append([today.isoformat(), guard, "raised"]); e["stop_px"] = guard
                self.log("mm_plan_trail", mk=mk, symbol=sym, old=cur, new=guard, level=round(lvl, 2))
                self.note(mk, f"{sym}: stop raised {cur} -> {guard} ({name} {lvl:.2f})")
                self.alert(f"moomoo {sym}: stop raised to {guard} from {cur} ({name} {lvl:.2f} less {self.net * 100:.0f}%)", key=f"mmplan:raised:{sym}:{today}")
            except Exception as ex:  # noqa: BLE001
                self.note(mk, f"{sym}: stop raise error, left at {e.get('stop_px')} ({str(ex)[:80]})")

    def _step(self, mk):
        n = self.now(mk); m = MMK[mk]; trading, open_now, after = self.session(mk, n); today = n.date().isoformat(); B = self.st[mk]
        tw = self.st.setdefault("trail_day", {})
        if trading and self.candles and TRAIL_AT[mk][0] <= (n.hour, n.minute) < TRAIL_AT[mk][1] and tw.get(mk) != today:
            tw[mk] = today; self._trail(mk, n)
        try:
            held = self._held(mk); held_ok = True
        except Exception:  # noqa: BLE001
            held, held_ok = {}, False
        plan_ids = None
        for sym, e in list(B.items()):
            st = e["state"]
            if st == "pending":
                o = self.mm.order(e["oid"], mk=m); term = any(t in o["status"] for t in TERMINAL)
                if o["dealt"] > 0 and ("FILLED_ALL" in o["status"] or term or after):
                    if not term:
                        self.mm.cancel(e["oid"], mk=m)
                    e.update(state="open", qty=float(o["dealt"]), entry=round(float(o["avg"] or e["entry"]), 4), filled=today)
                    ok = self._stop(mk, sym, e)
                    self.log("mm_plan_fill", mk=mk, symbol=sym, qty=e["qty"], avg=e["entry"], stop=e.get("stop_px"))
                    self.alert(f"moomoo {sym}: bought {e['qty']:g} @ {e['entry']:.2f} ({e.get('system')})"
                               + (f"; stop {e['stop_px']} placed (GTC)" if ok else "; STOP REFUSED - set it in moomoo"), key=f"mmplan:fill:{sym}:{today}")
                    continue
                if term:
                    self.note(mk, f"{sym}: buy {o['status']} without a fill - removed"); B.pop(sym); continue
                if not e.get("gtc"):
                    if e.get("session") and (today > e["session"] or (today == e["session"] and after)):
                        self.mm.cancel(e["oid"], mk=m); B.pop(sym)
                        self.note(mk, f"{sym}: day limit not filled by the close - cancelled"); continue
                    continue
                # GTC buy-stop upkeep (as gtt_buy_upkeep)
                why = None
                if e.get("month") != n.strftime("%Y-%m"):
                    why = "the month ended without the breakout (the trigger was that month's level)"
                else:
                    if plan_ids is None:
                        try:
                            plan_ids = {r["symbol"].replace(".AX", "") for r in self._rows(mk)[1].values() if r.get("kind") in STOP_KINDS}
                        except Exception:  # noqa: BLE001
                            plan_ids = False
                    if plan_ids is not False and sym not in plan_ids:
                        why = "the setup is no longer in the plan"
                    elif open_now:
                        lt = self._ltp(sym, mk)
                        if lt and e.get("stop") and lt <= e["stop"]:
                            why = f"the price {lt:.2f} fell to the plan stop {e['stop']:.2f}"
                        elif lt and e.get("trigger") and lt > e["trigger"] * (1 + self.chase):
                            if not e.get("above_seen"):
                                e["above_seen"] = time.time()
                            elif time.time() - e["above_seen"] >= 1200:
                                why = f"the price {lt:.2f} is {(lt / e['trigger'] - 1) * 100:.1f}% above its trigger - it would only buy a dip"
                        else:
                            e.pop("above_seen", None)
                if why:
                    self.mm.cancel(e["oid"], mk=m); B.pop(sym)
                    self.log("mm_plan_cancel", mk=mk, symbol=sym, why=why); self.note(mk, f"{sym}: buy-stop cancelled - {why}")
                    self.alert(f"moomoo {sym}: buy-stop cancelled - {why}.", key=f"mmplan:cx:{sym}:{today}")
            elif st == "open":
                if e.get("stop_oid"):
                    o = self.mm.order(e["stop_oid"], mk=m)
                    if o["dealt"] >= e["qty"] - 1e-9 and o["dealt"] > 0:
                        self._close(mk, sym, e, o["avg"], "protective stop"); continue
                elif e.get("stop_tries", 0) < 4 and time.time() - e.get("stop_last", 0) > 600:
                    e["stop_last"] = time.time(); self._stop(mk, sym, e)
                if held_ok and held.get(sym, 0) <= 0 and e.get("filled") and e["filled"] < today:
                    if e.get("stop_oid"):
                        try:
                            self.mm.cancel(e["stop_oid"], mk=m)
                        except Exception:  # noqa: BLE001
                            pass
                    self._close(mk, sym, e, None, "no longer held on moomoo (sold there)")
            elif st == "exiting":
                o = self.mm.order(e["exit_oid"], mk=m)
                if o["dealt"] >= e.get("exit_qty", e["qty"]) - 1e-9 and o["dealt"] > 0:
                    if o["dealt"] < e["qty"] - 1e-9:
                        e.update(state="open", qty=e["qty"] - o["dealt"]); self._stop(mk, sym, e); continue
                    self._close(mk, sym, e, o["avg"], e.get("why") or "plan exit"); continue
                xs = e.get("exit_session") or today
                if any(t in o["status"] for t in TERMINAL) or (o["dealt"] <= 0 and (today > xs or (today == xs and after))):
                    if not any(t in o["status"] for t in TERMINAL):
                        self.mm.cancel(e["exit_oid"], mk=m)
                    e["state"] = "open"; self._stop(mk, sym, e)
                    self.alert(f"moomoo {sym}: the sell did not fill ({o['status']}) - stop put back", key=f"mmplan:sellmiss:{sym}:{today}")

    def status(self):
        return dict(book={mk: self.st[mk] for mk in MMK}, done=self.st["done"][-40:], notes=self.st["notes"][-20:])
