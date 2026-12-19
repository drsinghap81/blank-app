"""Nifty put momentum (BTST) - PAPER always, LIVE only when switched on in the app (19 Dec 2026, Amritpal: "at 9.20am check CE and PE
nearest to 62.5 premium ... if that strike option premium goes up by 50% then buy it, SL is 50% below that premium, sell next day
at 9.25am" -> after the test "check a puts only version" -> "Put it for 1 lac live and paper too").

Rule (tested on his Breeze 1-minute Nifty weekly options, 29 Dec 2023 - 19 Oct 2026, claude/premium-62-5-momentum-buy-puts-only.md:
184 trades, 44% wins, +10.8 points a trade after 1% slippage a side, every year positive, worst fall 500 points; calls lost, so
PUTS ONLY):
  09:20 IST : the PUT of the current weekly expiry whose price is nearest Rs 62.5 (within 25% of it); note its strike and price.
              Not on the expiry day itself (the contract has no next morning) and not after 09:25 (a late restart skips the day).
  buy       : the first time that strike trades 50% above its 09:20 price, until 15:29 the same day.
  stop      : 50% below the buy price - a stop-limit SELL on Angel (limit 10% under the trigger), put again each morning (day orders),
              and watched by the bot (gap under the stop / order missing / jumped limit -> sold at the bid).
  exit      : 09:25 on the next trading day (limit just under the bid, re-priced every 30 s until it fills).
Size: 1 lot for each Rs 1 lakh set aside (default 1 lot = Rs 1 lakh). Buying options is paid in CASH on Angel (pledge margin does
not pay option premium): about Rs 6,000 a lot.
Two paper books: "p62" (the rule above; LIVE follows it) and "p100" (the same with the Rs 100 put, which tested better: paper only).
Paper costs: 1% of the premium each side + Rs 60 a lot a trade.
Safety: live is off by default and needs the app password + typing LIVE; the buy is never chased more than 10% over the trigger;
a part fill is kept with its own stop; the position is checked against Angel once a minute (sold by hand -> the stop is cancelled,
never a naked short); orders are only sent once the market has been seen moving today (exchange holidays); the app's square-off /
kill switch closes it."""
import json
import math
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
NAME, EX, STEP, SPOT, LOT = "NIFTY", "NFO", 50, "Nifty 50", 65
CFG = dict(setup="09:20", last_setup="09:25", last_buy="15:29", exit="09:25", up=1.5, stop=0.5, near=0.25, sl_room=0.10, chase=1.10,
           tick=0.05, slip=0.01, fee_lot=60.0, capital_lot=100000.0)
BOOKS = {"p62": 62.5, "p100": 100.0}
BOOK_NAME = {"p62": "Rs 62.5 put (live follows this)", "p100": "Rs 100 put (paper only)"}
LIVE_BOOK = "p62"
LIM = dict(lots=(1, 5))
HELD = ("stop_on", "long_nostop", "selling")


def now_ist():
    return datetime.now(IST)


def rnd(v, tick=0.05, up=False):
    n = v / tick
    return round(max(tick, (math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)) * tick), 2)


class PutMomentum:
    def __init__(self, broker, data_dir, log=None, alert=None):
        self.b = broker; self.dir = data_dir; self.c = dict(lots=1)
        self.sp = os.path.join(data_dir, "putmom_state.json"); self.hp = os.path.join(data_dir, "putmom_hist.jsonl")
        self.mp = os.path.join(data_dir, "putmom_mode.json"); self.cp = os.path.join(data_dir, "putmom_cfg.json")
        self.log = log or (lambda *a, **k: None); self.alert = alert or (lambda *a, **k: None)
        self.lock = threading.RLock(); self.thread = None; self.last_error = None; self.last_tick = None
        try:
            self.c["lots"] = int(min(LIM["lots"][1], max(LIM["lots"][0], json.load(open(self.cp)).get("lots", 1))))
        except Exception:  # noqa: BLE001
            pass
        self.st = self._load()

    # ------------------------------------------------------------------ settings / mode / state
    def set_cfg(self, lots=None):
        if lots is not None:
            lots = int(lots)
            if not LIM["lots"][0] <= lots <= LIM["lots"][1]:
                raise ValueError(f"lots must be between {LIM['lots'][0]} and {LIM['lots'][1]}")
            self.c["lots"] = lots
        json.dump(dict(lots=self.c["lots"]), open(self.cp, "w")); self.log("putmom_cfg", lots=self.c["lots"])
        return dict(lots=self.c["lots"])

    def live(self):
        try:
            return bool(json.load(open(self.mp)).get("live"))
        except Exception:  # noqa: BLE001
            return False

    def set_live(self, on):
        json.dump(dict(live=bool(on), at=time.time()), open(self.mp, "w"))

    def _load(self):
        try:
            st = json.load(open(self.sp))
        except Exception:  # noqa: BLE001
            st = {}
        st.setdefault("day", None); st.setdefault("setups", {}); st.setdefault("pos", {}); st.setdefault("live", None); st.setdefault("notes", [])
        st.setdefault("snap", {}); st.setdefault("moved", False); st.setdefault("stopped", False); st.setdefault("skip", None)
        return st

    def _save(self):
        tmp = self.sp + ".tmp"; json.dump(self.st, open(tmp, "w")); os.replace(tmp, self.sp)

    def note(self, txt):
        self.st["notes"] = (self.st.get("notes") or [])[-59:] + [f"{now_ist():%d %b %H:%M:%S} {txt}"]; self.log("putmom", note=txt)

    def _al(self, txt, key):
        self.alert("Nifty put momentum: " + txt, key=f"putmom:{key}")

    # ------------------------------------------------------------------ market data
    def next_expiry(self):
        today = now_ist().date()
        fut = [e for e in self.b.opt_expiries(NAME, exchange=EX) if e >= today]
        return fut[0] if fut else None

    def _quotes(self, toks):
        toks = [str(t) for t in toks if t]
        Q = (self.b.fo_quotes(EX, toks) or {}) if toks else {}
        for t, q in Q.items():                      # holiday guard: the market counts as open today once any watched price has changed
            p = q.get("ltp")
            if not p:
                continue
            if t not in self.st["snap"]:
                self.st["snap"][t] = p
            elif self.st["snap"][t] != p:
                self.st["moved"] = True
        return Q

    def _spot(self):
        return float(((self.b.index_quotes() or {}).get(SPOT) or {}).get("ltp") or 0)

    def lot_size(self, ex):
        try:
            return int(self.b.opt_lot(NAME, ex, exchange=EX)) or LOT
        except Exception:  # noqa: BLE001
            return LOT

    def pick(self, ex):
        """the puts nearest each book's premium -> {book: dict(strike, tsym, token, p0, trig)} (a book is left out when no put is
        within 25% of its premium)."""
        s = self._spot()
        if not s:
            raise RuntimeError("no Nifty price")
        k0 = round(s / STEP) * STEP; cand = {}
        for k in (k0 + i * STEP for i in range(-30, 5)):
            tk = self.b.opt_token(NAME, ex, k, "PE", exchange=EX)
            if tk:
                cand[k] = tk
        if not cand:
            raise RuntimeError(f"no Nifty puts found for {ex}")
        Q = self._quotes([v[0] for v in cand.values()]); out = {}
        for b, tp in BOOKS.items():
            best = None
            for k, (tok, tsym) in cand.items():
                p = (Q.get(str(tok)) or {}).get("ltp")
                if p and (best is None or abs(p - tp) < abs(best["p0"] - tp)):
                    best = dict(strike=k, tsym=tsym, token=str(tok), p0=round(float(p), 2))
            if best and abs(best["p0"] / tp - 1) <= CFG["near"]:
                best["trig"] = rnd(best["p0"] * CFG["up"], up=True); best["done"] = False; out[b] = best
        if not out and not any((q or {}).get("ltp") for q in Q.values()):
            raise RuntimeError("no option prices yet")
        return out, s

    # ------------------------------------------------------------------ the day
    def tick(self):
        """one pass (every 5 s in market hours)."""
        with self.lock:
            t = now_ist(); hm = t.strftime("%H:%M"); today = str(t.date())
            if self.st.get("day") != today:
                self.st.update(day=today, setups={}, snap={}, moved=False, stopped=False, skip=None, expiry=None)
            toks = [p["token"] for p in self.st["pos"].values()] + [s["token"] for s in self.st["setups"].values() if not s.get("done")]
            lv = self.st.get("live")
            if lv and lv.get("state") not in ("done", "failed"):
                toks.append(lv["token"])
            Q = self._quotes(set(toks))
            self._paper_manage(hm, today, Q)
            if lv and lv.get("state") not in ("done", "failed"):
                self._live_manage(hm, today, Q)
            if not self.st["setups"] and not self.st.get("skip") and hm >= CFG["setup"]:
                self._setup(hm, t.date())
            if self.st["setups"] and hm <= CFG["last_buy"] and not self.st.get("stopped"):
                self._triggers(hm, today, Q)
            self._save()

    def _setup(self, hm, today):
        if hm > CFG["last_setup"]:
            self.st["skip"] = f"the server reached 09:20 at {hm} (the test notes the strike at 09:20 only)"; self.note("no setup today: " + self.st["skip"]); return
        ex = self.next_expiry()
        if not ex:
            raise RuntimeError("no Nifty expiry found")
        self.st["expiry"] = str(ex)
        if ex == today:
            self.st["skip"] = "expiry day (the contract has no next morning)"; self.note("no setup today: " + self.st["skip"]); return
        S, spot = self.pick(ex)
        if not S:
            self.st["skip"] = "no put within 25% of the premium"; self.note("no setup today: " + self.st["skip"]); return
        self.st["setups"] = S; self.st["lot1"] = self.lot_size(ex)
        self.note("09:20 setup (Nifty %s, expiry %s): " % (f"{spot:,.1f}", ex) + " · ".join(f"{b} {s['tsym']} at {s['p0']:g}, buy at {s['trig']:g}" for b, s in S.items()))

    def _triggers(self, hm, today, Q):
        for b, s in self.st["setups"].items():
            if s.get("done") or b in self.st["pos"]:
                continue
            q = Q.get(s["token"]) or {}; p = q.get("ltp")
            if not p or p < s["trig"] or not self.st["moved"]:
                continue
            s["done"] = True; px = round(float(q.get("ask") or p), 2)
            if px < s["trig"] or px > p * 1.05:
                px = round(float(p), 2)
            qty = (self.st.get("lot1") or LOT) * self.c["lots"]
            self.st["pos"][b] = dict(book=b, day_in=today, t_in=hm, tsym=s["tsym"], token=s["token"], strike=s["strike"], p0=s["p0"], trig=s["trig"],
                                     entry=px, stop=rnd(px * CFG["stop"]), qty=qty, lots=self.c["lots"], now=p)
            self.note(f"{b}: bought {s['tsym']} at {px:g} (09:20 price {s['p0']:g} + 50% = {s['trig']:g}), stop {rnd(px * CFG['stop']):g}, {qty} qty (paper)")
            if b == LIVE_BOOK:
                lv = self.st.get("live")
                if self.live() and lv and lv.get("state") not in ("done", "failed"):
                    self.note("LIVE buy skipped: the previous live position is still being closed")
                elif self.live():
                    self._live_enter(s, q, qty, today)
                else:
                    self._al(f"paper bought {s['tsym']} at {px:g}, stop {rnd(px * CFG['stop']):g}; sells 09:25 next trading day", f"in:{today}")

    # ---- paper books
    def _paper_manage(self, hm, today, Q):
        for b, p in list(self.st["pos"].items()):
            q = Q.get(p["token"]) or {}; ltp = q.get("ltp")
            if not ltp:
                continue
            p["now"] = ltp
            if not self.st["moved"] and p["day_in"] != today:
                continue                                         # nothing has traded yet today (pre-open / holiday)
            if ltp <= p["stop"]:
                self._paper_close(b, p, round(min(p["stop"], ltp), 2), "stop", hm, today)
            elif p["day_in"] < today and hm >= CFG["exit"]:
                self._paper_close(b, p, round(float(q.get("bid") or ltp), 2), "09:25 next day", hm, today)

    def paper_pnl(self, p, px):
        return round((px * (1 - CFG["slip"]) - p["entry"] * (1 + CFG["slip"])) * p["qty"] - CFG["fee_lot"] * p.get("lots", 1))

    def _paper_close(self, b, p, px, why, hm, today):
        pnl = self.paper_pnl(p, px)
        self._hist(dict(book=b, day_in=p["day_in"], t_in=p["t_in"], day_out=today, t_out=hm, tsym=p["tsym"], strike=p["strike"], p0=p["p0"], entry=p["entry"],
                        exit=px, why=why, qty=p["qty"], pnl=pnl))
        del self.st["pos"][b]
        self.note(f"{b}: sold {p['tsym']} at {px:g} ({why}) - bought {p['entry']:g}, {'+' if pnl >= 0 else '-'}Rs {abs(pnl):,} after costs (paper)")
        if b == LIVE_BOOK:
            self._al(f"paper sold {p['tsym']} at {px:g} ({why}): {'+' if pnl >= 0 else '-'}Rs {abs(pnl):,}", f"out:{p['day_in']}")

    def _hist(self, row):
        with open(self.hp, "a") as f:
            f.write(json.dumps(row) + "\n")

    # ---- live
    def _om(self):
        try:
            return self.b.order_map()
        except Exception as ex:  # noqa: BLE001
            self.last_error = f"order book: {str(ex)[:120]}"; return None

    def _order(self, x, side, price, trigger=None):
        return self.b.nfo_order(exchange=EX, tsym=x["tsym"], token=x["token"], side=side, qty=x["qty"], price=price, trigger=trigger, product="CARRYFORWARD")

    def _cancel(self, oid, variety="NORMAL"):
        if not oid:
            return
        for v in (variety, "STOPLOSS", "NORMAL"):
            try:
                self.b.cancel_order(oid, v); return
            except Exception:  # noqa: BLE001
                continue

    def _live_enter(self, s, q, qty, today):
        ask = float(q.get("ask") or q.get("ltp") or 0); cap = s["trig"] * CFG["chase"]
        x = self.st["live"] = dict(tsym=s["tsym"], token=s["token"], strike=s["strike"], p0=s["p0"], trig=s["trig"], qty=qty, want=qty, day_in=today,
                                   t_in=now_ist().strftime("%H:%M"), state="buying", tries=1, at=time.time(), buy=None, sell=None, cap=round(cap, 2))
        if not ask or ask > cap:
            x.update(state="failed", err=f"price {ask:g} is more than 10% over the trigger {s['trig']:g} - not chased")
            self.note("LIVE not sent - " + x["err"]); self._al("LIVE buy not sent - " + x["err"], f"lvskip:{today}"); return
        px = rnd(min(ask * 1.02, cap), up=True)
        try:
            x["buy_oid"] = self._order(x, "BUY", px); x["buy_px"] = px
            self.note(f"LIVE: buy sent for {qty} {s['tsym']} at {px:g}")
        except Exception as ex:  # noqa: BLE001
            x.update(state="failed", err=str(ex)[:160]); self.note("LIVE buy refused - " + x["err"])
            self._al(f"LIVE buy of {s['tsym']} refused by Angel: {x['err']} (option buying needs cash)", f"lvrej:{today}")

    def _bought(self, x, avg, qty):
        x.update(buy=float(avg), qty=int(qty), state="long_nostop", stop=rnd(float(avg) * CFG["stop"]))
        self.note(f"LIVE: bought {x['qty']} {x['tsym']} at {x['buy']:g}")
        self._al(f"LIVE bought {x['qty']} {x['tsym']} at {x['buy']:g}, stop {x['stop']:g}; sells 09:25 next trading day", f"lvin:{x['day_in']}")
        self._place_stop(x)

    def _place_stop(self, x):
        trig = x["stop"]; lim = rnd(trig * (1 - CFG["sl_room"]))
        try:
            x["stop_oid"] = self._order(x, "SELL", lim, trigger=trig)
            x.update(state="stop_on", stop_lim=lim, stop_sent=time.time(), stop_day=str(now_ist().date())); x.pop("err", None); return True
        except Exception as ex:  # noqa: BLE001
            x.update(state="long_nostop", err=str(ex)[:160], stop_fail_at=time.time())
            self._al(f"Angel refused the stop order for {x['tsym']} ({x['err']}) - the bot watches the stop {trig:g} itself and tries again", f"lvsl:{x['day_in']}:{int(time.time() // 900)}")
            return False

    def _sell(self, x, why, Q=None, bump=0.02):
        q = (Q or {}).get(x["token"]) or (self._quotes([x["token"]]).get(x["token"]) or {})
        ref = q.get("bid") or q.get("ltp")
        x.update(sell_why=x.get("sell_why") or why, sell_tries=x.get("sell_tries", 0) + 1)
        if not ref:
            x.update(state="selling", sell_oid=None, sell_sent=time.time(), err="no price to sell at"); return
        px = rnd(max(CFG["tick"], ref * (1 - bump)))
        try:
            x["sell_oid"] = self._order(x, "SELL", px); x.update(state="selling", sell_px=px, sell_sent=time.time())
            self.note(f"LIVE: sell sent for {x['qty']} {x['tsym']} at {px:g} ({x['sell_why']})")
        except Exception as ex:  # noqa: BLE001
            x.update(state="selling", sell_oid=None, sell_sent=time.time(), err=str(ex)[:160])
            self._al(f"Angel refused the sell of {x['tsym']} ({x['err']}) - trying again; CHECK ANGEL if this repeats", f"lvsell:{x['day_in']}:{int(time.time() // 300)}")

    def _cancel_check(self, x, key, variety="NORMAL"):
        """cancel one of the position's own orders and read it again -> quantity it filled (0 when none)."""
        self._cancel(x.get(key), variety); time.sleep(1)
        o = (self._om() or {}).get(x.get(key)) or {}
        f = int(o.get("filled") or 0)
        if str(o.get("status", "")).lower() == "complete":
            f = f or int(o.get("qty") or x["qty"])
        return f, float(o.get("avg") or 0)

    def _sold(self, x, qty, avg, why):
        """qty of the position sold at avg: all of it -> done, part -> the rest stays."""
        x["sold_val"] = x.get("sold_val", 0.0) + qty * avg; x["sold_qty"] = x.get("sold_qty", 0) + qty; x["qty"] -= qty
        if x["qty"] <= 0:
            self._live_done(x, why)

    def _live_done(self, x, why):
        n = x.get("sold_qty", 0); x.update(state="done", why=why, sell=round(x["sold_val"] / n, 2) if n else None, qty=n or x.get("qty", 0))
        pnl = round((x["sell"] - x["buy"]) * n) if n and x.get("buy") else 0
        x["pnl"] = pnl; t = now_ist()
        self._hist(dict(book="live", day_in=x["day_in"], t_in=x.get("t_in"), day_out=str(t.date()), t_out=t.strftime("%H:%M"), tsym=x["tsym"], strike=x.get("strike"),
                        p0=x.get("p0"), entry=x.get("buy"), exit=x["sell"], why=why, qty=n, pnl=pnl))
        msg = f"LIVE closed {x['tsym']}: {why}" + (f" - bought {x['buy']:g}, sold {x['sell']:g}, {'+' if pnl >= 0 else '-'}Rs {abs(pnl):,} before charges" if n else "")
        self.note(msg); self._al(msg, f"lvout:{x['day_in']}")

    def _held(self, x):
        """quantity of the contract held on Angel now (None = could not read)."""
        try:
            return sum(int(p.get("netqty") or 0) for p in (self.b.fo_positions() or []) if p.get("tsym") == x["tsym"])
        except Exception:  # noqa: BLE001
            return None

    def _live_manage(self, hm, today, Q):
        x = self.st["live"]; om = self._om()
        if om is None:
            return
        now = time.time(); ltp = (Q.get(x["token"]) or {}).get("ltp") or 0
        st_ = lambda oid: str((om.get(oid) or {}).get("status", "")).lower()  # noqa: E731
        if ltp:
            x["last"] = ltp
        if x["state"] == "buying":
            o = om.get(x.get("buy_oid")) or {}; s = st_(x.get("buy_oid"))
            if s == "complete":
                self._bought(x, o.get("avg") or x.get("buy_px"), int(o.get("filled") or 0) or x["qty"])
            elif s == "rejected":
                x.update(state="failed", err=str(o.get("text") or "rejected")[:160]); self.note("LIVE buy rejected - " + x["err"])
                self._al(f"LIVE buy of {x['tsym']} rejected by Angel: {x['err']} (option buying needs cash)", f"lvrej:{today}")
            elif now - x["at"] > 30:
                f, avg = self._cancel_check(x, "buy_oid")
                if f > 0:
                    self.note(f"LIVE: the buy filled {f} of {x['qty']} before it was withdrawn - kept with its stop"); self._bought(x, avg or x.get("buy_px"), f); return
                ask = float((Q.get(x["token"]) or {}).get("ask") or ltp or 0)
                if x["tries"] >= 3 or not ask or ask > x["cap"] or hm > CFG["last_buy"]:
                    x.update(state="failed", err="not filled within 10% of the trigger"); self.note("LIVE buy not filled - no live trade today")
                    self._al(f"LIVE buy of {x['tsym']} did not fill within 10% of the trigger - no live trade today", f"lvnf:{today}"); return
                px = rnd(min(ask * 1.02, x["cap"]), up=True)
                try:
                    x["buy_oid"] = self._order(x, "BUY", px); x.update(buy_px=px, tries=x["tries"] + 1, at=now)
                except Exception as ex:  # noqa: BLE001
                    x.update(state="failed", err=str(ex)[:160]); self.note("LIVE re-priced buy refused - " + x["err"])
            return
        if x["state"] in ("stop_on", "long_nostop") and now - x.get("held_at", 0) >= 60:      # sold / changed by hand on Angel?
            x["held_at"] = now; h = self._held(x)
            if h is not None and h < x["qty"]:
                x["miss"] = x.get("miss", 0) + 1
                if x["miss"] >= 2:
                    if x["state"] == "stop_on":
                        f, avg = self._cancel_check(x, "stop_oid", "STOPLOSS")
                        if f > 0:
                            self._sold(x, min(f, x["qty"]), avg or x["stop"], "stop")
                            if x["state"] == "done":
                                return
                            h = self._held(x)
                            if h is None or h >= x["qty"]:
                                x["miss"] = 0; self._place_stop(x); return
                    if h <= 0:
                        self._live_done(x, "no longer held on Angel (sold by hand)"); return
                    self.note(f"LIVE: Angel holds {h} of {x['qty']} - quantity and stop cut to {h}"); x.update(qty=h, miss=0); self._place_stop(x); return
            elif h is not None:
                x["miss"] = 0
        exit_due = x["day_in"] < today and hm >= CFG["exit"] and self.st["moved"]
        if x["state"] == "stop_on":
            o = om.get(x.get("stop_oid")) or {}; s = st_(x.get("stop_oid"))
            if s == "complete":
                self._sold(x, int(o.get("filled") or 0) or x["qty"], float(o.get("avg") or x["stop"]), "stop"); return
            gone = s in ("rejected", "cancelled") or (not o and (x.get("stop_day") != today or now - x.get("stop_sent", now) > 30))
            if exit_due or (ltp and ltp <= x["stop"] and gone) or (ltp and ltp < x["stop_lim"] and now - x.setdefault("under_at", now) > 15):
                why = "09:25 next day" if exit_due and not (ltp and ltp <= x["stop"]) else "stop"
                if not gone:
                    f, avg = self._cancel_check(x, "stop_oid", "STOPLOSS")
                    if f > 0:
                        self._sold(x, min(f, x["qty"]), avg or x["stop"], "stop")
                        if x["state"] == "done":
                            return
                self._sell(x, why, Q); return
            if not (ltp and ltp < x["stop_lim"]):
                x.pop("under_at", None)
            if gone:
                if not self.st["moved"]:
                    return                                       # day orders are put again once the market is open
                if s in ("rejected", "cancelled"):
                    self.note(f"LIVE: stop order {s} on Angel ({str(o.get('text') or '')[:80]}) - placing it again")
                self._place_stop(x)
        elif x["state"] == "long_nostop":
            if exit_due or (ltp and ltp <= x["stop"] and (self.st["moved"] or x["day_in"] == today)):
                self._sell(x, "stop" if ltp and ltp <= x["stop"] else "09:25 next day", Q)
            elif now - x.get("stop_fail_at", 0) >= 60 and self.st["moved"]:
                self._place_stop(x)
        elif x["state"] == "selling":
            o = om.get(x.get("sell_oid")) or {}; s = st_(x.get("sell_oid"))
            if s == "complete":
                self._sold(x, int(o.get("filled") or 0) or x["qty"], float(o.get("avg") or x.get("sell_px") or 0), x.get("sell_why") or "sold")
            elif s == "rejected" or not x.get("sell_oid") or now - x.get("sell_sent", now) > 30:
                if x.get("sell_oid") and s != "rejected":
                    f, avg = self._cancel_check(x, "sell_oid")
                    if f > 0:
                        self._sold(x, min(f, x["qty"]), avg or x.get("sell_px") or 0, x.get("sell_why") or "sold")
                        if x["state"] == "done":
                            return
                if x.get("sell_tries", 0) == 6:
                    self._al(f"the sell of {x['tsym']} has not filled after 6 tries - CHECK ANGEL NOW (still trying)", f"lvsell6:{x['day_in']}")
                self._sell(x, x.get("sell_why") or "retry", Q, min(0.10, 0.02 + 0.01 * x.get("sell_tries", 0)))

    def live_pnl(self):
        x = self.st.get("live") or {}
        if not x.get("buy"):
            return 0
        if x.get("state") == "done":
            return x.get("pnl", 0)
        now = (self.st["pos"].get(LIVE_BOOK) or {}).get("now") or x.get("last") or x["buy"]
        return round(x.get("sold_val", 0.0) + x["qty"] * now - (x["qty"] + x.get("sold_qty", 0)) * x["buy"])

    # ------------------------------------------------------------------ app actions
    def stop_today(self):
        with self.lock:
            self.st["stopped"] = True; self.note("no new buy today (from the app); an open position keeps its stop and exit"); self._save()

    def flat_all(self, why="square-off from the app"):
        """close everything now: paper at the last price, the live position sold on Angel."""
        with self.lock:
            t = now_ist(); hm = t.strftime("%H:%M"); today = str(t.date())
            for b, p in list(self.st["pos"].items()):
                self._paper_close(b, p, round(p.get("now") or p["entry"], 2), why, hm, today)
            x = self.st.get("live")
            if x and x.get("state") == "buying":
                f, avg = self._cancel_check(x, "buy_oid")
                if f > 0:
                    x.update(buy=float(avg or x.get("buy_px")), qty=f, stop=rnd(float(avg or x.get("buy_px")) * CFG["stop"])); x["sell_why"] = why; self._sell(x, why)
                else:
                    x.update(state="failed", err=why)
            elif x and x.get("state") in ("stop_on", "long_nostop"):
                if x["state"] == "stop_on":
                    f, avg = self._cancel_check(x, "stop_oid", "STOPLOSS")
                    if f > 0:
                        self._sold(x, min(f, x["qty"]), avg or x["stop"], "stop")
                if x["state"] != "done":
                    x["sell_why"] = why; self._sell(x, why, bump=0.03)
            self.st["stopped"] = True; self._save()

    def kill_handover(self, why):
        """the app's kill switch / square-off sells the live position and cancels its orders itself: stop managing it here."""
        with self.lock:
            x = self.st.get("live"); self._handed = (time.time(), self.contracts())
            if x and x.get("state") in HELD + ("buying",):
                x.update(state="done", why=why); self.note(f"{why}: live position handed to the app's square-off")
        self.flat_all(why)

    def contracts(self):
        """tradingsymbols the bot holds on Angel now (for the kill switch)."""
        x = self.st.get("live") or {}
        out = [x["tsym"]] if x.get("state") in HELD + ("buying",) else []
        h = getattr(self, "_handed", None)
        if h and time.time() - h[0] < 300:
            out += [t for t in h[1] if t not in out]
        return out

    # ------------------------------------------------------------------ loop
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._loop, daemon=True); self.thread.start()

    def _loop(self):
        while True:
            t = now_ist()
            if t.weekday() < 5 and (9, 15) <= (t.hour, t.minute) <= (15, 30):
                try:
                    self.tick(); self.last_tick = t.strftime("%H:%M:%S"); self.last_error = None
                except Exception as ex:  # noqa: BLE001
                    self.last_error = str(ex)[:200]; self.log("putmom_error", error=self.last_error)
                time.sleep(5)
            else:
                time.sleep(30)

    def history(self):
        H = []
        try:
            for line in open(self.hp):
                try:
                    H.append(json.loads(line))
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
        out = {}
        for b in list(BOOKS) + ["live"]:
            P = [h["pnl"] for h in H if h.get("book") == b]; eq = pk = dd = 0
            for p in P:
                eq += p; pk = max(pk, eq); dd = min(dd, eq - pk)
            out[b] = dict(trades=len(P), pnl=sum(P), wins=sum(p > 0 for p in P), worst=min(P) if P else 0, max_dd=dd)
        out["rows"] = H[-30:]
        return out

    def status(self):
        st = self.st; lots = self.c["lots"]
        return dict(live=self.live(), cfg=dict(lots=lots, capital=CFG["capital_lot"] * lots, setup=CFG["setup"], exit=CFG["exit"], up=CFG["up"], stop=CFG["stop"],
                                               books=BOOKS, live_book=LIVE_BOOK),
                    book_names=BOOK_NAME, day=st.get("day"), expiry=st.get("expiry"), skip=st.get("skip"), stopped=st.get("stopped"), moved=st.get("moved"),
                    setups=st.get("setups"), pos={b: dict(p, pnl=self.paper_pnl(p, p.get("now") or p["entry"])) for b, p in st.get("pos", {}).items()},
                    live_pos=dict(st["live"], pnl=self.live_pnl()) if st.get("live") else None, notes=st.get("notes", [])[-20:],
                    last_tick=self.last_tick, last_error=self.last_error, running=bool(self.thread and self.thread.is_alive()), history=self.history())
