"""Top Bottom on moomoo - US and ASX ETFs, buy only (24 Nov 2026, Amritpal: "set up moomoo API and enable it for auto trading like Angel").

Tested versions: claude/top-bottom-us-screen.md (QQQ, SMH, XLF, XLE, XLK, SLV) and claude/top-bottom-asx-etf-test.md (TECH, HACK, OZR, ...).
Rules (ETF 1/2/2, buffer 0.05%): buy when price trades above the last swing top + 0.05% (skip if it opens > 1% above it); stop =
max(entry - 2%, last swing bottom - 0.05%), raised to the entry once the trade has been +2%; if the entry day CLOSES > 1% below the
entry, sell at the next open. Levels come from data/scan/tb_world.json (GitHub job after each close, tools/tb_world_prep.py).

What the server does, per market (US New York time, AU Sydney time):
  pre-open (US 09:05-09:29, AU 09:35-09:59), once a day:
    open trades  -> entry-day rule (sell at the open) or raise the GTC stop on moomoo to today's level
    flat ETFs    -> only if this market's automation is ON: a STOP-LIMIT buy for the day (trigger = level, limit = level + 1%)
                    sized at RISK % of the capital you set, capped at capital / number of ETFs, rounded down to whole shares
  in market hours every 2 minutes: fills -> protective GTC STOP sell; stop filled -> trade closed and logged.
If moomoo refuses stop orders (some paper accounts / markets) the server watches the price itself and sends limit orders instead.
MANUAL (automation off) stops NEW entries only; open trades keep their stops and the server keeps managing them.
Orders go to the account set on the server (MOOMOO_ENV: SIMULATE = paper by default, REAL only when you change it)."""
from __future__ import annotations

import json
import math
import os
import threading
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


def yahoo_snap(syms, mk):
    """27 Nov 2026: moomoo's API has no ASX quotes ("Unsupported quote market"). Yahoo's chart API instead - about 20 minutes delayed
    for ASX: fine for a daily rule's "has the level traded" check; the order's own limit (level + 1%) caps the price paid."""
    import requests
    out = {}
    for s_ in syms:
        t = s_ + (".AX" if mk == "AU" else "")
        try:
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{t}", params=dict(interval="5m", range="1d"),
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=15).json()
            res = r["chart"]["result"][0]; m = res["meta"]; q = res["indicators"]["quote"][0]
            hi = max([h for h in (q.get("high") or []) if h is not None] or [m.get("regularMarketPrice") or 0])
            lo = min([v for v in (q.get("low") or []) if v is not None] or [m.get("regularMarketPrice") or 0])
            out[s_] = dict(last=float(m["regularMarketPrice"]), high=float(hi), low=float(lo), open=None, prev=m.get("chartPreviousClose"), src="yahoo")
        except Exception:  # noqa: BLE001
            continue
    return out

MKT = {
    "US": dict(tz=ZoneInfo("America/New_York"), pre=(9, 5), open=(9, 30), close=(16, 0), cur="USD", name="US"),
    "AU": dict(tz=ZoneInfo("Australia/Sydney"), pre=(9, 35), open=(10, 0), close=(16, 0), cur="AUD", name="ASX"),
}
# 30 Nov 2026: exchange calendar. On 27 Nov (US half day, close 13:00 ET) the server still treated 13:00-16:00 as open: late buy-stops
# placed after the close were QUEUED by moomoo for Monday, and at 16:00 the server dropped them from its book ("not filled today")
# while they stayed live on moomoo -> orphans (fills with no stop) plus Monday's fresh copies. Holidays: no orders at all.
HOLIDAYS = {"US": {"2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
                   "2027-09-06", "2027-11-25", "2027-12-24"},
            "AU": {"2026-12-25", "2026-12-28", "2027-01-01", "2027-01-26", "2027-03-26", "2027-03-29", "2027-04-26", "2027-06-14",
                   "2027-12-27", "2027-12-28"}}
EARLY_CLOSE = {"US": {"2026-11-27": (13, 0), "2026-12-24": (13, 0), "2027-11-26": (13, 0)}, "AU": {"2026-12-24": (14, 10), "2026-12-31": (14, 10),
                                                                          "2027-12-24": (14, 10), "2027-12-31": (14, 10)}}
TERMINAL = ("FILLED_ALL", "CANCELLED", "FAILED", "DELETED", "DISABLED", "TIMEOUT")
DEFAULT_SYMS = {"US": ["QQQ", "SMH", "XLF", "XLE"], "AU": ["TECH", "HACK", "OZR", "ASIA"]}
DAY_SL, MAX_SL, BE, GAP = 0.01, 0.02, 0.02, 0.01


def tick(px, mk):
    return 0.005 if mk == "AU" and px < 2 else 0.01


def up(px, mk):
    t = tick(px, mk); return round(math.ceil(px / t - 1e-9) * t, 3)


def down(px, mk):
    t = tick(px, mk); return round(math.floor(px / t + 1e-9) * t, 3)


class MMTB:
    def __init__(self, mm, data_dir, levels, log, alert, auto_on, live_on):
        self.mm, self.levels, self.log, self.alert, self.auto_on, self.live_on = mm, levels, log, alert, auto_on, live_on
        self.path = os.path.join(data_dir, "mm_tb.json"); self.lock = threading.Lock()
        try:
            self.st = json.load(open(self.path))
        except Exception:  # noqa: BLE001
            self.st = {}
        self.st.setdefault("cfg", {}); self.st.setdefault("pos", {}); self.st.setdefault("day", {}); self.st.setdefault("trades", [])
        self.st.setdefault("notes", [])
        for mk in MKT:
            c = self.st["cfg"].setdefault(mk, {}); c.setdefault("capital", 0.0); c.setdefault("risk_pct", 1.0); c.setdefault("symbols", DEFAULT_SYMS[mk])
            self.st["pos"].setdefault(mk, {})

    # ------------------------------------------------------------------ helpers
    def _save(self):
        tmp = self.path + ".tmp"; json.dump(self.st, open(tmp, "w"), default=str); os.replace(tmp, self.path)

    def note(self, mk, txt):
        t = datetime.now(MKT[mk]["tz"]).strftime("%d %b %H:%M")
        self.st["notes"] = (self.st["notes"] + [f"{t} {MKT[mk]['name']}: {txt}"])[-60:]; self.log("mm_tb", mk=mk, note=txt)

    def now(self, mk):
        return datetime.now(MKT[mk]["tz"])

    def set_cfg(self, mk, capital=None, risk_pct=None, symbols=None):
        with self.lock:
            c = self.st["cfg"][mk]
            if capital is not None:
                c["capital"] = max(0.0, float(capital))
            if risk_pct is not None:
                c["risk_pct"] = min(2.0, max(0.1, float(risk_pct)))
            if symbols:
                c["symbols"] = [s.strip().upper() for s in symbols if s.strip()][:10]
            self._save(); return c

    def status(self):
        L = {}
        try:
            W = self.levels() or {}
            for mk in MKT:
                M = (W.get("markets") or {}).get(mk) or {}
                L[mk] = dict(asof=M.get("asof"), rows={s: dict(close=r.get("close"), buy_lvl=r.get("buy_lvl"), bot_stop=r.get("bot_stop"))
                                                     for s, r in (M.get("symbols") or {}).items() if s in self.st["cfg"][mk]["symbols"]})
        except Exception as ex:  # noqa: BLE001
            L["error"] = str(ex)[:160]
        return dict(cfg=self.st["cfg"], pos=self.st["pos"], trades=self.st["trades"][-40:], notes=self.st["notes"][-20:], levels=L,
                    unsupported=self.st.get("unsupported", {}), au_paper_blocked=getattr(self.mm, "env_name", "") == "SIMULATE",
                    env=getattr(self.mm, "env_name", "?"), enabled=bool(getattr(self.mm, "enabled", False) and getattr(self.mm, "trade_on", False)))

    def _place(self, mk, sym, side, qty, otype, price, aux=None, tif="DAY"):
        no = self.st.setdefault("unsupported", {}).setdefault(mk, [])
        if otype in no:
            raise RuntimeError(f"{otype} not supported on this account (remembered)")
        if not self.live_on():
            self.note(mk, f"DRY RUN (Live orders off): would {side} {qty} {sym} {otype} {price}{' trigger ' + str(aux) if aux else ''}")
            return "DRY"
        try:
            return self.mm.place(sym, side, qty, otype, price, aux=aux, tif=tif, mk=mk, remark="trenddesk-tb")
        except Exception as ex:
            if otype in ("STOP", "STOP_LIMIT") and "not support" in str(ex).lower():
                no.append(otype); self.note(mk, f"moomoo: {otype} orders not supported here - the server watches prices and sends limit orders instead")
            raise

    def _order(self, mk, oid):
        if oid == "DRY":
            return dict(status="DRY", dealt=0.0, avg=0.0)
        return self.mm.order(oid, mk=mk)

    def _cancel(self, mk, oid):
        if oid and oid != "DRY":
            try:
                self.mm.cancel(oid, mk=mk)
            except Exception as ex:  # noqa: BLE001
                self.note(mk, f"cancel {oid} failed: {str(ex)[:80]}")

    # ------------------------------------------------------------------ loop
    def step(self):
        if not (getattr(self.mm, "enabled", False) and getattr(self.mm, "trade_on", False)):
            return
        with self.lock:
            for mk in MKT:
                try:
                    self._step(mk)
                except Exception as ex:  # noqa: BLE001
                    self.note(mk, f"error: {str(ex)[:160]}")
            self._save()

    def _step(self, mk):
        n = self.now(mk); hm = (n.hour, n.minute); today = n.date().isoformat(); M = dict(MKT[mk])
        if n.weekday() >= 5 or today in HOLIDAYS.get(mk, ()):
            return
        M["close"] = EARLY_CLOSE.get(mk, {}).get(today, M["close"])
        if M["pre"] <= hm < (M["close"][0] - 1, M["close"][1]) and self.st["day"].get(mk) != today:
            # 27 Nov 2026: also when the server was down / restarting through the pre-open window - run it late (no chasing)
            self.st["day"][mk] = today; self._preopen(mk, n, late=hm >= M["open"])
        # 27 Nov 2026 (Amritpal switched ASX on at 09:51, after the 09:35 check had already passed with it off): automation turned on
        # later in the day still places today's buy-stops while the market is open - only for ETFs still BELOW their buy level
        # (a level already crossed today is skipped, not chased), up to an hour before the close.
        if self.st.get("ent_v") != 2:                # 27 Nov 2026: the first late-entry version marked the day done after a failed
            self.st["ent_v"] = 2; self.st["ent"] = {}  # price read - let today's entries run once more
        if M["pre"] <= hm < (M["close"][0] - 1, M["close"][1]) and self.st.setdefault("ent", {}).get(mk) != today and self.auto_on(mk) \
                and self.st["day"].get(mk) == today:
            self._entries(mk, n, late=hm >= M["open"])
        if M["open"] <= hm <= (M["close"][0], M["close"][1] + 10) and self.st["pos"][mk]:
            self._monitor(mk, n, hm >= M["close"])

    def _preopen(self, mk, n, late=False):
        if mk == "AU" and getattr(self.mm, "env_name", "") == "SIMULATE":
            if self.st["pos"]["AU"] or self.auto_on("AU"):
                self.note(mk, "moomoo's paper trading does not cover ASX through the API - ASX runs only on the real account")
                self.alert("moomoo Top Bottom ASX: moomoo's paper account can't trade ASX through the API - nothing placed (US paper works)",
                           key=f"mmtb:aupaper:{n.date()}")
            return
        W = self.levels() or {}; Mk = (W.get("markets") or {}).get(mk) or {}; asof = Mk.get("asof"); S = Mk.get("symbols") or {}
        today = n.date()
        if not asof or date.fromisoformat(asof) >= today or (today - date.fromisoformat(asof)).days > 5:
            self.note(mk, f"levels are not from the last session (as of {asof}) - nothing placed today")
            self.alert(f"moomoo Top Bottom {MKT[mk]['name']}: levels are stale (as of {asof}); no new orders today", key=f"mmtb:stale:{mk}:{today}")
            return
        P = self.st["pos"][mk]; cfg = self.st["cfg"][mk]
        # 1. open trades: entry-day rule, then the stop
        for sym, p in list(P.items()):
            bar = S.get(sym)
            if p["state"] == "pending" or p["state"] == "watch":
                # 30 Nov 2026: a day order is NOT assumed expired - one placed after an early close is queued for the next session.
                o = self._order(mk, p["entry_oid"]) if p.get("entry_oid") and p["state"] == "pending" else dict(status="", dealt=0.0, avg=0.0)
                if o["dealt"] > 0:
                    self._cancel(mk, p["entry_oid"]); self._opened(mk, sym, p, o["avg"], o["dealt"], n)
                    self.note(mk, f"{sym}: the previous session's buy had filled {o['dealt']:g} - now tracked, stop placed")
                    continue
                if p.get("entry_oid") and not any(t in o["status"] for t in TERMINAL):
                    self._cancel(mk, p["entry_oid"]); self.note(mk, f"{sym}: cancelled the previous session's buy-stop ({o['status'] or 'still open'})")
                P.pop(sym)
                continue
            if p["state"] != "open" or not bar:
                continue
            e = p["entry"]; p["hi"] = max(p.get("hi") or e, bar["high"]); p["be"] = p.get("be") or p["hi"] >= e * (1 + BE)
            if p.get("entry_date") == bar["date"] and bar["close"] < e * (1 - DAY_SL):
                px = down(bar["close"] * 0.97, mk)
                if self._sell_keep_stop(mk, sym, p, px, "entry-day close more than 1% below entry"):
                    self.note(mk, f"{sym}: entry day closed {bar['close']} < {e * (1 - DAY_SL):.3f} -> sell {p['qty']} at the open")
                    self.alert(f"moomoo {sym}: entry-day rule - selling {p['qty']} at the open", key=f"mmtb:eds:{mk}:{sym}:{today}")
                continue
            ns = max(e * (1 - MAX_SL), bar.get("bot_stop") or 0.0)
            if p["be"]:
                ns = max(ns, e)
            ns = down(ns, mk)
            if ns > (p.get("stop") or 0) + tick(ns, mk) / 2:
                old = p.get("stop"); p["stop"] = ns
                if p.get("stop_oid"):
                    self._move_stop(mk, sym, p, ns)
                self.note(mk, f"{sym}: stop raised {old} -> {ns}{' (breakeven)' if p['be'] and ns >= e else ''}")
        self._orphans(mk, n)
        if self.auto_on(mk):
            self._entries(mk, n, late=late)

    def _orphans(self, mk, n):
        """30 Nov 2026: open buy orders this bot placed on moomoo (remark trenddesk-tb) that its book no longer tracks - e.g. the 27 Nov
        half-day ones queued for Monday. Cancelled before today's orders go in, so there is never a second copy or a fill without a stop.
        One that already filled (part or all) is cancelled for the rest and reported: the shares need a stop set by hand."""
        if not self.live_on():
            return
        try:
            L = self.mm.orders_today(mk)
        except Exception as ex:  # noqa: BLE001
            self.note(mk, f"couldn't read moomoo's open orders ({str(ex)[:80]}) - stale-order check skipped"); return
        mine = {str(p.get(k)) for p in self.st["pos"][mk].values() for k in ("entry_oid", "stop_oid", "exit_oid") if p.get(k)}
        for o in L:
            if o.get("remark") != "trenddesk-tb" or o.get("side") != "BUY" or str(o["id"]) in mine or any(t in o["status"] for t in TERMINAL):
                continue
            self._cancel(mk, o["id"])
            if o.get("dealt", 0) > 0:
                self.note(mk, f"{o['sym']}: untracked buy {o['id']} had filled {o['dealt']:g} @ {o.get('avg')} - rest cancelled; SET A STOP in moomoo")
                self.alert(f"moomoo {o['sym']}: an old Top Bottom buy filled {o['dealt']:g} @ {o.get('avg')} outside the bot's book - "
                           "set a stop in moomoo", key=f"mmtb:orph:{mk}:{o['id']}")
            else:
                self.note(mk, f"{o['sym']}: cancelled an old buy order the bot no longer tracked ({o['id']}, {o['status']})")

    def _entries(self, mk, n, late=False):
        """2. new entries (only with this market's automation on). late = placed during the session: skip ETFs already at / above
        their level today (the rule doesn't chase)."""
        W = self.levels() or {}; Mk = (W.get("markets") or {}).get(mk) or {}; S = Mk.get("symbols") or {}; asof = Mk.get("asof")
        if not asof or date.fromisoformat(asof) >= n.date() or (n.date() - date.fromisoformat(asof)).days > 5:
            return                                                   # stale levels: the pre-open check already said so
        P = self.st["pos"][mk]; cfg = self.st["cfg"][mk]
        cap = float(cfg.get("capital") or 0); syms = cfg.get("symbols") or []
        if cap <= 0 or not syms:
            self.note(mk, "automation on but no capital set - nothing placed"); return
        snap = {}
        if late:
            try:
                snap = self._snap([x for x in syms if x not in P], mk) or {}
            except Exception as ex:  # noqa: BLE001
                # 27 Nov 2026: moomoo gives no ASX quotes to this account ("Unsupported quote market"). Place the day's stop-limits
                # anyway: one only fills between the level and level + 1% - the same window the pre-open order allows.
                snap = None; self.note(mk, f"no live price from moomoo ({str(ex)[:60]}) - placing the stop-limits without the price check")
        self.st.setdefault("ent", {})[mk] = n.date().isoformat()
        cap = float(cfg.get("capital") or 0); syms = cfg.get("symbols") or []
        if cap <= 0 or not syms:
            self.note(mk, "automation on but no capital set - nothing placed"); return
        used = sum(p.get("qty", 0) * (p.get("entry") or p.get("trig") or 0) for p in P.values())
        try:
            cash = float(self.mm.cash(mk))
        except Exception:  # noqa: BLE001
            cash = cap
        for sym in syms:
            if sym in P or sym not in S:
                continue
            bar = S[sym]; lv = bar.get("buy_lvl")
            if not lv:
                continue
            if late and snap is not None:
                q0 = snap.get(sym) or {}; hi = q0.get("high") or q0.get("last")
                if not hi:
                    self.note(mk, f"{sym}: no price - not placed"); continue
                if hi >= lv:
                    self.note(mk, f"{sym}: already traded at/above {lv} today ({hi}) - level skipped, not chased"); continue
            trig = up(lv, mk); lim = down(lv * (1 + GAP), mk); st0 = max(lv * (1 - MAX_SL), bar.get("bot_stop") or 0.0)
            if st0 >= trig * 0.995:
                st0 = trig * (1 - MAX_SL)
            st0 = down(st0, mk)
            q = math.floor(min(cap * cfg["risk_pct"] / 100 / max(trig - st0, 1e-9), cap / len(syms) / lim))
            if q < 1:
                self.note(mk, f"{sym}: capital too small for one share at {trig}"); continue
            if used + q * lim > cap or q * lim > cash:
                self.note(mk, f"{sym}: skipped - not enough of the capital / cash left for {q} x {lim}"); continue
            try:
                oid = self._place(mk, sym, "BUY", q, "STOP_LIMIT", lim, aux=trig, tif="DAY"); soft = False
            except Exception as ex:  # noqa: BLE001
                oid = None; soft = True; self.note(mk, f"{sym}: stop-limit refused ({str(ex)[:80]}) - the server watches {trig} itself")
            P[sym] = dict(state="watch" if soft else "pending", entry_oid=oid, trig=trig, lim=lim, qty=q, stop0=st0, placed=n.date().isoformat())
            used += q * lim
            self.note(mk, f"{sym}: buy-stop {q} @ {trig} (limit {lim}, stop {st0})")
        n_new = sum(1 for p in P.values() if p["state"] in ("pending", "watch") and p.get("placed") == n.date().isoformat())
        if n_new:
            self.alert(f"moomoo Top Bottom {MKT[mk]['name']}: {n_new} buy-stop(s) for today: " + ", ".join(
                f"{s} {p['qty']} @ {p['trig']}" for s, p in P.items() if p["state"] in ("pending", "watch")), key=f"mmtb:pre:{mk}:{n.date()}")

    def _snap(self, syms, mk):
        """moomoo quotes; for ASX (no API quotes) Yahoo's, ~20 min delayed."""
        try:
            return self.mm.snapshot(syms, mk=mk)
        except Exception as ex:  # noqa: BLE001
            if "Unsupported quote market" not in str(ex):
                raise
        y = yahoo_snap(syms, mk)
        if not y:
            raise RuntimeError("no price: moomoo has no ASX quotes and Yahoo did not answer")
        return y

    def _monitor(self, mk, n, after_close):
        P = self.st["pos"][mk]; snap = None
        soft = [s for s, p in P.items() if p["state"] == "watch" or (p["state"] == "open" and not p.get("stop_oid"))]
        if soft:
            try:
                snap = self._snap(soft, mk)
            except Exception as ex:  # noqa: BLE001
                self.note(mk, f"price check failed: {str(ex)[:80]}")
        # 19 Dec 2026 (audit): what moomoo really holds - an ETF sold by hand there left the bot's GTC stop order working (in a margin
        # account that stop could open a short). None = could not be read (nothing is changed then).
        held = None
        if self.live_on() and any(p["state"] == "open" for p in P.values()):
            try:
                held = {x["sym"]: x["qty"] for x in self.mm.positions(mk)}
            except Exception:  # noqa: BLE001
                held = None
        for sym, p in list(P.items()):
            st = p["state"]
            if st == "open" and held is not None and held.get(sym, 0) <= 0 and (p.get("entry_date") or "") < n.date().isoformat():
                p["gone"] = p.get("gone", 0) + 1
                if p["gone"] >= 2:                               # two checks in a row (2 minutes apart): not a blip
                    so = self._order(mk, p["stop_oid"]) if p.get("stop_oid") else None
                    if so and so["dealt"] > 0:
                        self._closed(mk, sym, p, so["avg"], "stop", n); continue
                    if p.get("stop_oid"):
                        self._cancel(mk, p["stop_oid"]); p["stop_oid"] = None
                    last = ((snap or {}).get(sym) or {}).get("last") or p.get("stop") or p["entry"]
                    self._closed(mk, sym, p, last, "no longer held on moomoo (sold there)", n)
                    continue
            elif st == "open":
                p.pop("gone", None)
            if st == "pending":
                o = self._order(mk, p["entry_oid"])
                if o["dealt"] > 0 and ("FILLED_ALL" in o["status"] or after_close or "CANCEL" in o["status"]):
                    self._opened(mk, sym, p, o["avg"], o["dealt"], n)
                elif "CANCEL" in o["status"] or "FAIL" in o["status"] or "DELETED" in o["status"] or (after_close and o["dealt"] == 0):
                    if after_close and not any(t in o["status"] for t in TERMINAL):
                        self._cancel(mk, p["entry_oid"])          # 30 Nov 2026: never leave it live on moomoo once dropped here
                    P.pop(sym); self.note(mk, f"{sym}: buy-stop not filled today ({o['status']})")
            elif st == "watch":
                q = (snap or {}).get(sym) or {}; last = q.get("last")
                if last and p["trig"] <= last <= p["lim"] and not after_close:
                    try:
                        p["entry_oid"] = self._place(mk, sym, "BUY", p["qty"], "NORMAL", p["lim"]); p["state"] = "pending"
                        self.note(mk, f"{sym}: traded {last} above {p['trig']} -> limit buy {p['qty']} @ {p['lim']}")
                    except Exception as ex:  # noqa: BLE001
                        self.note(mk, f"{sym}: buy refused ({str(ex)[:80]})"); P.pop(sym)
                elif after_close:
                    P.pop(sym)
            elif st == "open":
                if p.get("stop_oid"):
                    o = self._order(mk, p["stop_oid"])
                    if o["dealt"] >= p["qty"] - 1e-9 and o["dealt"] > 0:
                        self._closed(mk, sym, p, o["avg"], "stop", n); continue
                rest = p.get("stop_rest", p.get("stop")) if p.get("stop_oid") else None
                if rest is None or rest < p["stop"] - tick(p["stop"], mk) / 2:
                    last = ((snap or {}).get(sym) or {}).get("last")
                    if last and last <= p["stop"] and not after_close:
                        if self._sell_keep_stop(mk, sym, p, down(last * 0.99, mk), "stop (watched by the server)"):
                            self.note(mk, f"{sym}: {last} at/below stop {p['stop']} -> sell")
            elif st == "exiting":
                o = self._order(mk, p.get("exit_oid"))
                so = self._order(mk, p["stop_oid"]) if p.get("stop_oid") else None
                if so and so["dealt"] > 0 and o["dealt"] <= 0:          # the resting stop got there first: drop our sell
                    self._cancel(mk, p.get("exit_oid")); time.sleep(0 if self.mock else 1)
                    o = self._order(mk, p.get("exit_oid"))
                    if o["dealt"] <= 0:
                        p["stop_oid"] = None; self._closed(mk, sym, p, so["avg"], "stop", n); continue
                if o["dealt"] >= p["qty"] - 1e-9 and o["dealt"] > 0:
                    self._after_exit(mk, sym, p)
                    self._closed(mk, sym, p, o["avg"], p.get("why") or "exit", n)

    @property
    def mock(self):
        return type(self.mm).__name__ == "MockMoomoo"

    # 27 Nov 2026 (Amritpal: real money - be very accurate): a position is never left without a stop
    def _sell_keep_stop(self, mk, sym, p, px, why):
        """place the exit sell while the resting stop stays. If moomoo refuses (shares locked by the stop), cancel the stop, sell,
        and if that is refused too put the stop straight back. True when a sell order is working."""
        try:
            p["exit_oid"] = self._place(mk, sym, "SELL", p["qty"], "NORMAL", px)
        except Exception as ex:  # noqa: BLE001
            if not p.get("stop_oid"):
                self.note(mk, f"{sym}: sell refused ({str(ex)[:80]}) - sell it in moomoo"); return False
            self._cancel(mk, p["stop_oid"]); old = p["stop_oid"]; p["stop_oid"] = None
            try:
                p["exit_oid"] = self._place(mk, sym, "SELL", p["qty"], "NORMAL", px)
                self.note(mk, f"{sym}: sell needed the stop {old} cancelled first (moomoo: {str(ex)[:60]})")
            except Exception as ex2:  # noqa: BLE001
                try:
                    p["stop_oid"] = self._place(mk, sym, "SELL", p["qty"], "STOP", p["stop"], aux=p["stop"], tif="GTC"); p["stop_rest"] = p["stop"]
                    self.note(mk, f"{sym}: sell refused ({str(ex2)[:80]}) - stop put back at {p['stop']}; sell it in moomoo")
                except Exception as ex3:  # noqa: BLE001
                    self.note(mk, f"{sym}: sell AND stop refused ({str(ex3)[:60]}) - NO STOP, sell it in moomoo now")
                    self.alert(f"moomoo {sym}: exit and stop both refused - sell it in moomoo now", key=f"mmtb:nostop:{mk}:{sym}")
                return False
        p["state"] = "exiting"; p["why"] = why
        return True

    def _after_exit(self, mk, sym, p):
        """our sell filled: cancel the resting stop; if it filled as well, buy the extra straight back."""
        oid = p.get("stop_oid")
        if not oid:
            return
        self._cancel(mk, oid); p["stop_oid"] = None
        if not self.mock:
            time.sleep(1)
        o = self._order(mk, oid)
        if o["dealt"] > 0:
            try:
                self._place(mk, sym, "BUY", o["dealt"], "MARKET" if mk == "US" else "NORMAL",
                            0 if mk == "US" else round(float(o["avg"]) * 1.02, 2))
                self.note(mk, f"{sym}: the stop ALSO filled ({o['dealt']:g}) - bought the extra back")
                self.alert(f"moomoo {sym}: stop and exit both filled - extra {o['dealt']:g} bought back; check moomoo", key=f"mmtb:dbl:{mk}:{sym}")
            except Exception as ex:  # noqa: BLE001
                self.alert(f"moomoo {sym}: stop and exit both filled - buy back {o['dealt']:g} in moomoo NOW ({str(ex)[:60]})", key=f"mmtb:dbl:{mk}:{sym}")

    def _move_stop(self, mk, sym, p, ns):
        """raise the resting stop in place; if moomoo won't modify it, place the new one first and cancel the old one after."""
        oid = p["stop_oid"]
        if oid != "DRY":
            try:
                self.mm.modify(oid, p["qty"], ns, aux=ns, mk=mk); p["stop_rest"] = ns; return
            except Exception as ex:  # noqa: BLE001
                self.note(mk, f"{sym}: stop modify refused ({str(ex)[:60]}) - placing a new one")
        try:
            new = self._place(mk, sym, "SELL", p["qty"], "STOP", ns, aux=ns, tif="GTC")
        except Exception as ex:  # noqa: BLE001
            self.note(mk, f"{sym}: new stop refused ({str(ex)[:60]}) - the old stop stays at {p.get('stop_rest')}; the server watches {ns}")
            return
        self._cancel(mk, oid); p["stop_oid"] = new; p["stop_rest"] = ns

    def _opened(self, mk, sym, p, avg, qty, n):
        p.update(state="open", entry=round(float(avg), 4), qty=float(qty), entry_date=n.date().isoformat(), hi=float(avg), be=False)
        st0 = min(p.get("stop0") or avg * (1 - MAX_SL), down(avg * 0.999, mk)); p["stop"] = st0
        try:
            p["stop_oid"] = self._place(mk, sym, "SELL", qty, "STOP", st0, aux=st0, tif="GTC"); p["stop_rest"] = st0
        except Exception as ex:  # noqa: BLE001
            p["stop_oid"] = None; self.note(mk, f"{sym}: stop order refused ({str(ex)[:80]}) - the server watches {st0} itself")
        self.note(mk, f"{sym}: BOUGHT {qty:g} @ {avg} - stop {st0}")
        self.alert(f"moomoo {sym}: bought {qty:g} @ {avg} (Top Bottom {MKT[mk]['name']}); stop {st0}", key=f"mmtb:fill:{mk}:{sym}:{n.date()}")

    def _closed(self, mk, sym, p, px, why, n):
        pnl = (float(px) - p["entry"]) * p["qty"]
        self.st["trades"].append(dict(mk=mk, sym=sym, entry=p["entry"], exit=round(float(px), 4), qty=p["qty"], entry_date=p.get("entry_date"),
                                      exit_date=n.date().isoformat(), pnl=round(pnl, 2), pct=round((float(px) / p["entry"] - 1) * 100, 2), why=why))
        self.st["pos"][mk].pop(sym, None)
        self.note(mk, f"{sym}: SOLD {p['qty']:g} @ {px} ({why}) P&L {pnl:+.2f} {MKT[mk]['cur']}")
        self.alert(f"moomoo {sym}: sold {p['qty']:g} @ {px} ({why}), P&L {pnl:+.2f} {MKT[mk]['cur']}", key=f"mmtb:sold:{mk}:{sym}:{n.date()}")
