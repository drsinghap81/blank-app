"""Nifty expiry-day short straddle - PAPER always, LIVE only when switched on in the app (4 Dec 2026, Amritpal: "Put this and
automate", after the minute-data test on his PC's Breeze files, claude/intraday-straddle-minute-data-test.md).

Rule (the only intraday course schedule that held up, 147 expiries 2023-26, about Rs 36k a year a lot after costs, every year positive):
  when   : Nifty weekly expiry days only (the nearest NIFTY option expiry in Angel's scrip master is today).
  entry  : 09:20 IST - the strike near the Nifty level whose CE and PE prices are closest (smallest CE - PE gap); SELL 1 CE + 1 PE.
           Not sent after 09:25 (a restart late in the morning skips the day instead of entering at another time than the test).
  stops  : each leg on its own, 30% above its sell price (a stop-limit BUY on Angel right after the fill, limit 10% over the trigger).
  exit   : 15:15 - whatever is still open is bought back (limit just above the ask, re-priced every 30 s).
Two paper books run side by side from the same entry prices:
  "course" - the course rule above (backtest +Rs 1.70 L on 147 expiries, worst day -Rs 4.9k, worst run -Rs 8k);
  "be"     - after the first leg stops, the other leg's stop moves to its own sell price (+Rs 1.29 L, smaller drawdown).
LIVE follows the book chosen in the settings (course by default). Paper costs as in the test: per leg per side 0.5 pt + 0.3% of the
premium, STT 0.1% of the sell value, 0.05% exchange and other charges on turnover, Rs 80 brokerage per lot for the 4 orders.
Sensex (BSE, Thursday expiry, 4 Dec 2026): the same rule on Sensex weekly options in a second instance (name="SENSEX", files
straddle_sensex_*), strike step 100 - paper while its own minute-data test is pending.
Safety: live is off by default and needs the app password + typing LIVE; a margin check before the sells; if only one leg sells,
the other is bought back at once (no half straddle by accident); every stop order is watched every 5 s - missing, rejected or
triggered-but-unfilled stops are replaced by a buy-back; the app's square-off / kill switch closes it."""
import json
import math
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
# 4 Dec 2026 (Amritpal: "What about Sensex ... set it up"): the same rule on BSE Sensex weekly options (Thursday expiry) - PAPER only
# until his Sensex minute-data test confirms it; its own state files, settings and Live switch.
UNDER = {"NIFTY": dict(ex="NFO", step=50, spot="Nifty 50", lot=65, label="Nifty", files="straddle"),
         "SENSEX": dict(ex="BFO", step=100, spot="Sensex", lot=20, label="Sensex", files="straddle_sensex")}
CFG = dict(entry="09:20", last_entry="09:25", eod="15:15", stop_pct=0.30, sl_room=0.10,
           margin_lot=300000.0, tick=0.05)
LIM = dict(lots=(1, 10))
RULES = ("course", "be")
RULE_NAME = dict(course="course rule (each leg's own 30% stop)", be="other leg's stop to its sell price after the first stop")


def now_ist():
    return datetime.now(IST)


def rnd(v, tick=0.05, up=False):
    n = v / tick
    return round((math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)) * tick, 2)


def cost_per_unit(sell, buy, lot):
    """test costs per unit of one leg: slippage both sides, STT on the sell, charges on turnover, brokerage share."""
    return (0.5 + 0.003 * sell) + (0.5 + 0.003 * buy) + 0.001 * sell + 0.0005 * (sell + buy) + 40.0 / max(1, lot)


class ExpiryStraddle:
    def __init__(self, broker, data_dir, log=None, alert=None, name="NIFTY"):
        self.b = broker; self.dir = data_dir; self.name = name; self.u = UNDER[name]; self.c = dict(lots=1, rule="course"); f = self.u["files"]
        self.sp = os.path.join(data_dir, f + "_state.json"); self.hp = os.path.join(data_dir, f + "_hist.jsonl")
        self.mp = os.path.join(data_dir, f + "_mode.json"); self.cp = os.path.join(data_dir, f + "_cfg.json")
        self.log = log or (lambda *a, **k: None); self.alert = alert or (lambda *a, **k: None)
        self.lock = threading.RLock(); self.thread = None; self.last_error = None; self.last_tick = None
        self._load_cfg(); self.st = self._load()

    # ------------------------------------------------------------------ settings / mode / state
    def _load_cfg(self):
        try:
            c = json.load(open(self.cp))
            if "lots" in c:
                self.c["lots"] = int(min(LIM["lots"][1], max(LIM["lots"][0], c["lots"])))
            if c.get("rule") in RULES:
                self.c["rule"] = c["rule"]
        except Exception:  # noqa: BLE001
            pass

    def set_cfg(self, lots=None, rule=None):
        if lots is not None:
            lots = int(lots)
            if not LIM["lots"][0] <= lots <= LIM["lots"][1]:
                raise ValueError(f"lots must be between {LIM['lots'][0]} and {LIM['lots'][1]}")
            self.c["lots"] = lots
        if rule is not None:
            if rule not in RULES:
                raise ValueError("rule must be course or be")
            self.c["rule"] = rule
        json.dump(dict(lots=self.c["lots"], rule=self.c["rule"]), open(self.cp, "w"))
        self.log("straddle_cfg", lots=self.c["lots"], rule=self.c["rule"])
        return dict(lots=self.c["lots"], rule=self.c["rule"])

    def live(self):
        try:
            return bool(json.load(open(self.mp)).get("live"))
        except Exception:  # noqa: BLE001
            return False

    def set_live(self, on):
        json.dump(dict(live=bool(on), at=time.time()), open(self.mp, "w"))

    def _blank(self):
        return dict(day=str(now_ist().date()), expiry=None, is_expiry=None, legs={}, books={}, live={}, notes=[], stopped=False, done=False)

    def _load(self):
        try:
            st = json.load(open(self.sp))
            if st.get("day") == str(now_ist().date()):
                return st
        except Exception:  # noqa: BLE001
            pass
        return self._blank()

    def _save(self):
        tmp = self.sp + ".tmp"; json.dump(self.st, open(tmp, "w")); os.replace(tmp, self.sp)

    def note(self, txt):
        self.st.setdefault("notes", []).append(f"{now_ist():%d %b %H:%M:%S} {txt}"); self.st["notes"] = self.st["notes"][-40:]
        self.log("straddle", note=txt)

    # ------------------------------------------------------------------ market data
    def next_expiry(self):
        E = self.b.opt_expiries(self.name, exchange=self.u["ex"])
        today = now_ist().date()
        fut = [e for e in E if e >= today]
        return fut[0] if fut else None

    def _quotes(self, toks):
        return self.b.fo_quotes(self.u["ex"], [str(t) for t in toks]) or {}

    def _spot(self):
        q = self.b.index_quotes() or {}
        return float((q.get(self.u["spot"]) or {}).get("ltp") or 0)

    def pick(self, ex):
        """strike with the smallest CE - PE gap among the 5 strikes around the Nifty level -> (strike, ce, pe, quotes)."""
        s = self._spot()
        if not s:
            raise RuntimeError(f"no {self.u['label']} price")
        k0 = round(s / self.u["step"]) * self.u["step"]; cand = {}
        for k in (k0 + i * self.u["step"] for i in (-2, -1, 0, 1, 2)):
            ce = self.b.opt_token(self.name, ex, k, "CE", exchange=self.u["ex"]); pe = self.b.opt_token(self.name, ex, k, "PE", exchange=self.u["ex"])
            if ce and pe:
                cand[k] = (ce, pe)
        if not cand:
            raise RuntimeError(f"no {self.name} options found for {ex}")
        Q = self._quotes([t for v in cand.values() for t in (v[0][0], v[1][0])])
        best = None
        for k, (ce, pe) in cand.items():
            a, b = (Q.get(str(ce[0])) or {}).get("ltp"), (Q.get(str(pe[0])) or {}).get("ltp")
            if a and b and (best is None or abs(a - b) < best[0]):
                best = (abs(a - b), k, ce, pe)
        if not best:
            raise RuntimeError("no option prices yet")
        return best[1], best[2], best[3], Q, s

    def lot_size(self, ex):
        try:
            return int(self.b.opt_lot(self.name, ex, exchange=self.u["ex"])) or self.u["lot"]
        except Exception:  # noqa: BLE001
            return self.u["lot"]

    # ------------------------------------------------------------------ the day
    def tick(self):
        """one pass (every 5 s in market hours)."""
        with self.lock:
            t = now_ist(); hm = t.strftime("%H:%M")
            if self.st.get("day") != str(t.date()):
                self.st = self._blank()
            if self.st.get("is_expiry") is None:
                ex = self.next_expiry()
                self.st["expiry"] = str(ex) if ex else None; self.st["is_expiry"] = bool(ex and ex == t.date())
                self.note(f"today is {'a ' + self.u['label'] + ' expiry day - straddle at 09:20' if self.st['is_expiry'] else 'not a ' + self.u['label'] + ' expiry day'} (next expiry {ex})")
                self._save()
            if not self.st["is_expiry"] or self.st.get("done"):
                return
            if not self.st.get("legs"):
                if hm < CFG["entry"] or self.st.get("stopped"):
                    return
                if hm > CFG["last_entry"]:
                    self.st["done"] = True; self.note(f"no entry: the server reached the straddle at {hm}, after {CFG['last_entry']} (the test enters at 09:20 only)")
                    self._save(); return
                self._enter(date.fromisoformat(self.st["expiry"])); self._save(); return
            self._manage(hm); self._save()

    def _enter(self, ex):
        k, ce, pe, Q, spot = self.pick(ex)
        lot1 = self.lot_size(ex); qty = lot1 * self.c["lots"]
        legs = {}
        for typ, (tok, tsym) in (("CE", ce), ("PE", pe)):
            q = Q.get(str(tok)) or {}
            px = q.get("bid") or q.get("ltp")
            legs[typ] = dict(tsym=tsym, token=str(tok), entry=round(px, 2), now=q.get("ltp"))
        self.st.update(strike=k, spot=round(spot, 2), lot1=lot1, qty=qty, lots=self.c["lots"], rule=self.c["rule"], legs=legs, at=now_ist().strftime("%H:%M:%S"))
        for b in RULES:
            self.st["books"][b] = {typ: dict(stop=rnd(L["entry"] * (1 + CFG["stop_pct"]), up=True), exit=None, why=None) for typ, L in legs.items()}
        self.note(f"sold the {k:g} straddle ({self.u['label']} {spot:,.1f}): CE {legs['CE']['entry']:g} + PE {legs['PE']['entry']:g} = "
                  f"{legs['CE']['entry'] + legs['PE']['entry']:.2f}, stops {self.st['books']['course']['CE']['stop']:g} / {self.st['books']['course']['PE']['stop']:g}, {self.c['lots']} lot{'s' if self.c['lots'] > 1 else ''} ({qty})")
        if self.live():
            self._live_enter()
        else:
            self.alert(f"{self.u['label']} expiry straddle (paper): sold {k:g} CE {legs['CE']['entry']:g} + PE {legs['PE']['entry']:g}", key=f"strd:{self.name}:in:{self.st['day']}")

    # ---- paper books
    def _manage(self, hm):
        L = self.st["legs"]; Q = self._quotes([v["token"] for v in L.values()])
        for typ, v in L.items():
            q = Q.get(v["token"]) or {}
            if q.get("ltp"):
                v["now"] = q["ltp"]; v["ask"] = q.get("ask") or q["ltp"]
        eod = hm >= CFG["eod"]
        for b, B in self.st["books"].items():
            for typ, x in B.items():
                if x["exit"] is not None:
                    continue
                p = L[typ].get("now")
                if p and p >= x["stop"]:
                    x.update(exit=x["stop"], why="stop", at=hm); self.note(f"{b}: {typ} stop hit at {x['stop']:g} ({hm})")
                    if b == "be":
                        o = "PE" if typ == "CE" else "CE"
                        if B[o]["exit"] is None:
                            B[o]["stop"] = L[o]["entry"]; self.note(f"be: {o} stop moved to its sell price {L[o]['entry']:g}")
                            if (L[o].get("now") or 0) >= L[o]["entry"]:     # already above it: out at the price now
                                B[o].update(exit=round(L[o].get("ask") or L[o]["now"], 2), why="stop (moved)", at=hm)
                elif eod and p:
                    x.update(exit=round(L[typ].get("ask") or p, 2), why="15:15", at=hm)
        if self.st.get("live", {}).get("on"):
            self._live_manage(hm, Q)
        if (eod or self.st.get("stopped")) and all(x["exit"] is not None for B in self.st["books"].values() for x in B.values()) and self._live_done():
            self._finish()

    def book_pnl(self, b):
        B = self.st["books"].get(b) or {}; L = self.st["legs"]; q = self.st.get("qty") or 0; out = 0.0
        for typ, x in B.items():
            e = L[typ]["entry"]; px = x["exit"] if x["exit"] is not None else L[typ].get("now") or e
            out += (e - px - cost_per_unit(e, px, q)) * q
        return round(out)

    def _finish(self):
        self.st["done"] = True
        h = dict(day=self.st["day"], strike=self.st.get("strike"), qty=self.st.get("qty"), lots=self.st.get("lots"), at=self.st.get("at"),
                 entry={k: v["entry"] for k, v in self.st["legs"].items()},
                 legs={k: dict(tsym=v["tsym"], token=v["token"]) for k, v in self.st["legs"].items()},
                 books={b: dict(pnl=self.book_pnl(b), legs={k: dict(exit=x["exit"], why=x["why"], at=x.get("at"), stop=x.get("stop")) for k, x in B.items()}) for b, B in self.st["books"].items()})
        lv = self.st.get("live") or {}
        if lv.get("on"):
            h["live"] = dict(rule=lv.get("rule"), pnl=self.live_pnl(), legs={k: dict(sell=x.get("sell"), buy=x.get("buy")) for k, x in (lv.get("legs") or {}).items()})
        with open(self.hp, "a") as f:
            f.write(json.dumps(h) + "\n")
        msg = " · ".join(f"{b} {'+' if v['pnl'] >= 0 else '-'}Rs {abs(v['pnl']):,}" for b, v in h["books"].items())
        if h.get("live"):
            msg += f" · LIVE {'+' if h['live']['pnl'] >= 0 else '-'}Rs {abs(h['live']['pnl']):,} (before charges)"
        self.note("day closed: " + msg); self.alert(self.u["label"] + " expiry straddle closed: " + msg, key=f"strd:{self.name}:done:{self.st['day']}")

    # ---- live
    def _om(self):
        try:
            return self.b.order_map()
        except Exception as ex:  # noqa: BLE001
            self.last_error = f"order book: {str(ex)[:120]}"; return None

    def _live_enter(self):
        lv = self.st["live"] = dict(on=True, rule=self.c["rule"], legs={})
        rf = getattr(self, "room_fn", None)       # 10 Dec 2026: the app's F&O room (SEBI cash half + pledge budget), as for the condors
        if rf:
            try:
                room = float(rf()); need = CFG["margin_lot"] * self.c["lots"]
                if room < need:
                    lv.update(on=False, why=f"F&O room Rs {room:,.0f} < about Rs {need:,.0f} needed (cash half / pledge budget in Auto)")
                    self.note("LIVE not sent - " + lv["why"]); self.alert(self.u["label"] + " expiry straddle NOT sent live - " + lv["why"], key=f"strd:{self.name}:room:{self.st['day']}")
                    return
            except Exception as ex:  # noqa: BLE001
                self.note(f"F&O room check failed ({str(ex)[:80]}) - Angel's own check applies")
        try:
            acc = self.b.account(); rm = acc.get("rms") or {}
            free = rm.get("availablelimitmargin") or rm.get("net") or acc.get("net") or 0
            need = CFG["margin_lot"] * self.c["lots"]
            if free and free < need:
                lv.update(on=False, why=f"margin: Angel shows Rs {free:,.0f} free, the straddle needs about Rs {need:,.0f}")
                self.note("LIVE not sent - " + lv["why"]); self.alert(self.u["label"] + " expiry straddle NOT sent live - " + lv["why"], key=f"strd:{self.name}:mg:{self.st['day']}")
                return
        except Exception as ex:  # noqa: BLE001
            self.note(f"margin check failed ({str(ex)[:80]}) - sending anyway, Angel checks margin itself")
        for typ, v in self.st["legs"].items():
            px = rnd(max(CFG["tick"], (v["entry"]) * 0.98))
            x = lv["legs"][typ] = dict(tsym=v["tsym"], token=v["token"], qty=self.st["qty"], sell=None, buy=None, state="selling", tries=1, at=time.time())
            try:
                x["sell_oid"] = self.b.nfo_order(exchange=self.u["ex"], tsym=v["tsym"], token=v["token"], side="SELL", qty=self.st["qty"], price=px)
            except Exception as ex:  # noqa: BLE001
                x.update(state="failed", err=str(ex)[:140])
        bad = [k for k, x in lv["legs"].items() if x["state"] == "failed"]
        if bad:
            self._abort_half(f"Angel refused the {'/'.join(bad)} sell: {lv['legs'][bad[0]].get('err')}")
        else:
            self.note(f"LIVE: sell orders sent for {self.st['legs']['CE']['tsym']} and {self.st['legs']['PE']['tsym']} ({self.st['qty']} each)")

    def _abort_half(self, why):
        """one leg did not sell: buy back any leg that did, cancel the rest, no live straddle today."""
        lv = self.st["live"]; self.note("LIVE aborted - " + why)
        om = self._om() or {}
        for typ, x in lv["legs"].items():
            if x.get("sell_oid") and x["state"] == "selling":
                o = om.get(x["sell_oid"]) or {}
                if str(o.get("status", "")).lower() == "complete":
                    x["sell"] = float(o.get("avg") or 0); x["state"] = "short"
                elif not self._cancel_sell(x):
                    x["state"] = "cancelled"
            if x["state"] in ("short", "stop_on"):
                self._cancel(x.get("stop_oid"), "STOPLOSS"); self._buy_back(typ, x, "no half straddle")
        lv["aborted"] = why
        self.alert(self.u["label"] + " expiry straddle LIVE aborted: " + why + " - any filled leg is being bought back", key=f"strd:{self.name}:ab:{self.st['day']}")

    def _cancel_sell(self, x):
        """19 Dec 2026 (audit): withdraw a leg's sell and look again: a sell that filled (fully or partly) while it was being cancelled
        is a real short and is kept as one (with its own stop), never recorded as cancelled. -> True when (part of) it sold."""
        self._cancel(x.get("sell_oid"))
        time.sleep(1)
        o = (self._om() or {}).get(x.get("sell_oid")) or {}
        f = int(o.get("filled") or 0); s_ = str(o.get("status", "")).lower()
        if s_ == "complete" or f > 0:
            x.update(sell=float(o.get("avg") or 0), qty=f or x["qty"], state="short")
            self.note(f"LIVE: a sell filled while it was being cancelled ({x['qty']} at {x['sell']:g}) - kept as a short")
            return True
        return False

    def _cancel(self, oid, variety="NORMAL"):
        if not oid:
            return
        for v in (variety, "STOPLOSS", "NORMAL"):
            try:
                self.b.cancel_order(oid, v); return
            except Exception:  # noqa: BLE001
                continue

    def _place_stop(self, typ, x, trig):
        trig = rnd(trig, up=True); lim = rnd(trig * (1 + CFG["sl_room"]), up=True)
        for _ in range(2):
            try:
                x["stop_oid"] = self.b.nfo_order(exchange=self.u["ex"], tsym=x["tsym"], token=x["token"], side="BUY", qty=x["qty"], price=lim, trigger=trig)
                x.update(state="stop_on", stop=trig, stop_lim=lim, stop_sent=time.time()); return True
            except Exception as ex:  # noqa: BLE001
                x["err"] = str(ex)[:140]
        self.alert(f"{self.u['label']} straddle {typ}: Angel refused the stop order ({x.get('err')}) - buying the leg back", key=f"strd:{self.name}:sl:{typ}:{self.st['day']}")
        self._buy_back(typ, x, "stop refused"); return False

    def _buy_back(self, typ, x, why, bump=0.02):
        if x.get("buy_oid") and x["state"] == "buying":
            return
        q = (self._quotes([x["token"]]).get(x["token"]) or {})
        ref = q.get("ask") or q.get("ltp") or (self.st["legs"].get(typ) or {}).get("now")
        if not ref:
            # 19 Dec 2026 (audit): a leg that could not be bought back stays in a state that is retried every 30 s (and at 15:15);
            # before, it stayed "short" and was never looked at again
            x.update(err="no price to buy back", state="short_nostop", buy_why=why, buy_fail_at=time.time()); return
        px = rnd(ref * (1 + bump), up=True)
        try:
            x["buy_oid"] = self.b.nfo_order(exchange=self.u["ex"], tsym=x["tsym"], token=x["token"], side="BUY", qty=x["qty"], price=px)
            x.update(state="buying", buy_why=why, buy_px=px, buy_sent=time.time(), buy_tries=x.get("buy_tries", 0) + 1)
            self.note(f"LIVE {typ}: buy-back sent at {px:g} ({why})")
        except Exception as ex:  # noqa: BLE001
            x.update(err=str(ex)[:140], state="short_nostop", buy_why=why, buy_fail_at=time.time(), buy_tries=x.get("buy_tries", 0) + 1)
            self.alert(f"{self.u['label']} straddle {typ}: Angel refused the buy-back ({x['err']}) - CHECK ANGEL NOW, the leg is still short", key=f"strd:{self.name}:bb:{typ}:{int(time.time() // 60)}")

    def _live_manage(self, hm, Q):
        lv = self.st["live"]
        if lv.get("aborted") and all(x["state"] in ("done", "cancelled", "failed") for x in lv["legs"].values()):
            return
        om = self._om()
        if om is None:
            return
        now = time.time()
        for typ, x in lv["legs"].items():
            st_ = lambda oid: str((om.get(oid) or {}).get("status", "")).lower()  # noqa: E731
            if x["state"] == "selling":
                s = st_(x.get("sell_oid"))
                if s == "complete":
                    x["sell"] = float(om[x["sell_oid"]].get("avg") or 0); x["state"] = "short"
                    self.note(f"LIVE {typ}: sold at {x['sell']:g}")
                    self._place_stop(typ, x, x["sell"] * (1 + CFG["stop_pct"]))
                elif s == "rejected":
                    x["err"] = str((om.get(x["sell_oid"]) or {}).get("text") or "rejected")[:140]; x["state"] = "failed"
                    self._abort_half(f"Angel rejected the {typ} sell: {x['err']}"); return
                elif now - x["at"] > 45:
                    if x["tries"] >= 3:
                        if self._cancel_sell(x):
                            self._place_stop(typ, x, x["sell"] * (1 + CFG["stop_pct"]))
                        else:
                            x["state"] = "failed"; x["err"] = "not filled in 3 tries"
                        self._abort_half(f"the {typ} sell did not fill"); return
                    if self._cancel_sell(x):
                        self._place_stop(typ, x, x["sell"] * (1 + CFG["stop_pct"])); continue
                    q = Q.get(x["token"]) or {}
                    px = rnd(max(CFG["tick"], (q.get("bid") or q.get("ltp") or 0) * (0.98 - 0.01 * x["tries"])))
                    try:
                        x["sell_oid"] = self.b.nfo_order(exchange=self.u["ex"], tsym=x["tsym"], token=x["token"], side="SELL", qty=x["qty"], price=px); x["tries"] += 1; x["at"] = now
                    except Exception as ex:  # noqa: BLE001
                        x["state"] = "failed"; x["err"] = str(ex)[:140]; self._abort_half(f"re-priced {typ} sell refused: {x['err']}"); return
            elif x["state"] == "stop_on":
                s = st_(x.get("stop_oid")); o = om.get(x.get("stop_oid")) or {}
                if s == "complete":
                    x.update(buy=float(o.get("avg") or 0), state="done", why="stop"); self.note(f"LIVE {typ}: stop filled at {x['buy']:g}")
                    self.alert(f"{self.u['label']} straddle {typ} stopped: sold {x['sell']:g}, bought back {x['buy']:g}", key=f"strd:{self.name}:st:{typ}:{self.st['day']}")
                    self._other_after_stop(typ)
                elif s in ("rejected", "cancelled") or (not o and now - x.get("stop_sent", now) > 30):
                    self.alert(f"{self.u['label']} straddle {typ}: stop order {s or 'missing'} on Angel ({str(o.get('text') or '')[:80]}) - placing it again", key=f"strd:{self.name}:sl2:{typ}:{self.st['day']}")
                    ltp = (Q.get(x["token"]) or {}).get("ltp") or 0
                    if ltp and ltp >= x["stop"]:
                        self._buy_back(typ, x, "past the stop")
                    else:
                        self._place_stop(typ, x, x["stop"])
                else:
                    ltp = (Q.get(x["token"]) or {}).get("ltp") or 0
                    if ltp and ltp > x["stop_lim"]:              # triggered but the limit was jumped: chase it
                        x.setdefault("over_at", now)
                        if now - x["over_at"] > 15:
                            self._cancel(x["stop_oid"], "STOPLOSS"); self._buy_back(typ, x, "price jumped over the stop limit", 0.04)
                    else:
                        x.pop("over_at", None)
                    if hm >= CFG["eod"] and x["state"] == "stop_on":
                        self._cancel(x["stop_oid"], "STOPLOSS"); self._buy_back(typ, x, "15:15")
            elif x["state"] == "buying":
                s = st_(x.get("buy_oid"))
                if s == "complete":
                    x.update(buy=float(om[x["buy_oid"]].get("avg") or 0), state="done", why=x.get("buy_why")); self.note(f"LIVE {typ}: bought back at {x['buy']:g} ({x['why']})")
                    if x["why"] in ("past the stop", "price jumped over the stop limit", "stop refused"):
                        self._other_after_stop(typ)
                elif s == "rejected" or now - x.get("buy_sent", now) > 30:
                    if s != "rejected":
                        self._cancel(x["buy_oid"])
                    x["state"] = "short_nostop"
                    if x.get("buy_tries", 0) >= 6:
                        self.alert(f"{self.u['label']} straddle {typ}: buy-back still not filled after 6 tries - CHECK ANGEL NOW", key=f"strd:{self.name}:bb6:{typ}:{self.st['day']}")
                    self._buy_back(typ, x, x.get("buy_why") or "retry", 0.02 + 0.01 * x.get("buy_tries", 0))
            elif x["state"] == "short_nostop":
                if now - x.get("buy_fail_at", 0) >= 30 or hm >= CFG["eod"]:
                    self._buy_back(typ, x, x.get("buy_why") or "retry", min(0.10, 0.02 + 0.01 * x.get("buy_tries", 0)))

    def _other_after_stop(self, typ):
        lv = self.st["live"]
        if lv.get("rule") != "be":
            return
        o = "PE" if typ == "CE" else "CE"; y = lv["legs"].get(o) or {}
        if y.get("state") != "stop_on" or not y.get("sell"):
            return
        self._cancel(y["stop_oid"], "STOPLOSS")
        ltp = (self._quotes([y["token"]]).get(y["token"]) or {}).get("ltp") or 0
        if ltp and ltp >= y["sell"]:
            self._buy_back(o, y, "at its sell price after the other leg stopped")
        else:
            self._place_stop(o, y, y["sell"]); self.note(f"LIVE {o}: stop moved to its sell price {y['sell']:g}")

    def _live_done(self):
        lv = self.st.get("live") or {}
        if not lv.get("on"):
            return True
        return all(x["state"] in ("done", "cancelled", "failed") for x in (lv.get("legs") or {}).values())

    def live_pnl(self):
        lv = self.st.get("live") or {}; out = 0.0
        for typ, x in (lv.get("legs") or {}).items():
            if x.get("sell"):
                b = x.get("buy") if x.get("buy") is not None else (self.st["legs"].get(typ) or {}).get("now") or x["sell"]
                out += (x["sell"] - b) * x["qty"]
        return round(out)

    # ------------------------------------------------------------------ app actions
    def stop_today(self):
        with self.lock:
            self.st["stopped"] = True; self.note("no straddle today (from the app)"); self._save()

    def flat_all(self, why="square-off from the app"):
        """close everything now: paper legs at the last price, live legs bought back on Angel."""
        with self.lock:
            hm = now_ist().strftime("%H:%M"); L = self.st.get("legs") or {}
            for B in (self.st.get("books") or {}).values():
                for typ, x in B.items():
                    if x["exit"] is None and L.get(typ):
                        x.update(exit=round(L[typ].get("now") or L[typ]["entry"], 2), why=why, at=hm)
            lv = self.st.get("live") or {}
            for typ, x in (lv.get("legs") or {}).items():
                if x["state"] == "selling":
                    if self._cancel_sell(x):
                        self._buy_back(typ, x, why, 0.03)
                    else:
                        x["state"] = "cancelled"
                elif x["state"] in ("stop_on", "short", "short_nostop"):
                    self._cancel(x.get("stop_oid"), "STOPLOSS"); self._buy_back(typ, x, why, 0.03)
            self.st["stopped"] = True
            if L and self._live_done() and not self.st.get("done"):
                self._finish()
            self._save()

    def kill_handover(self, why):
        """the app's kill switch / square-off closes the live legs and cancels their orders itself: stop managing them here (no second
        buy), book them at the last price, close the paper books and stand down for the day."""
        with self.lock:
            L = self.st.get("legs") or {}; self._handed = (time.time(), self.contracts())
            for typ, x in ((self.st.get("live") or {}).get("legs") or {}).items():
                if x.get("state") == "selling":
                    x["state"] = "cancelled"
                elif x.get("state") in ("short", "stop_on", "short_nostop", "buying"):
                    x.update(state="done", why=why, buy=x.get("buy") or (L.get(typ) or {}).get("now"))
            self.note(f"{why}: live legs handed to the app's square-off")
        self.flat_all(why)

    def contracts(self):
        """tradingsymbols the straddle is short on Angel now (for the kill switch)."""
        lv = self.st.get("live") or {}
        out = [x["tsym"] for x in (lv.get("legs") or {}).values() if x.get("state") in ("short", "stop_on", "buying", "short_nostop")]
        h = getattr(self, "_handed", None)                      # still named for the kill switch's own square-off for 5 minutes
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
                    self.last_error = str(ex)[:200]; self.log("straddle_error", error=self.last_error)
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
        for b in RULES:
            P = [h["books"][b]["pnl"] for h in H if b in (h.get("books") or {})]
            eq = pk = dd = 0
            for p in P:
                eq += p; pk = max(pk, eq); dd = min(dd, eq - pk)
            out[b] = dict(days=len(P), pnl=sum(P), wins=sum(p > 0 for p in P), worst=min(P) if P else 0, max_dd=dd)
        L = [h["live"]["pnl"] for h in H if h.get("live")]
        out["live"] = dict(days=len(L), pnl=sum(L))
        out["by_day"] = [dict(day=h["day"], strike=h.get("strike"), course=h["books"].get("course", {}).get("pnl"), be=h["books"].get("be", {}).get("pnl"),
                              live=(h.get("live") or {}).get("pnl")) for h in H[-20:]]
        return out

    def status(self):
        st = self.st
        try:
            nx = st.get("expiry") or (str(self.next_expiry()) if self.b else None)
        except Exception:  # noqa: BLE001
            nx = None
        return dict(name=self.name, label=self.u["label"], exchange=self.u["ex"], live=self.live(), cfg=dict(lots=self.c["lots"], rule=self.c["rule"], stop_pct=CFG["stop_pct"], entry=CFG["entry"], eod=CFG["eod"],
                                               margin_lot=CFG["margin_lot"]),
                    rules=RULE_NAME, day=st.get("day"), next_expiry=nx, is_expiry=st.get("is_expiry"), stopped=st.get("stopped"), done=st.get("done"),
                    strike=st.get("strike"), spot=st.get("spot"), qty=st.get("qty"), lot1=st.get("lot1"), at=st.get("at"), legs=st.get("legs"),
                    books={b: dict(legs=B, pnl=self.book_pnl(b)) for b, B in (st.get("books") or {}).items()},
                    live_book=dict(st.get("live") or {}, pnl=self.live_pnl()) if st.get("live") else None,
                    notes=st.get("notes", [])[-15:], last_tick=self.last_tick, last_error=self.last_error,
                    running=bool(self.thread and self.thread.is_alive()), history=self.history())
