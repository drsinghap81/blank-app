"""ETH 5-minute 20/200 SMA squeeze breakout with the Bollinger walk filter, CoinDCX futures prices - paper books + LIVE (5 Dec 2026,
Amritpal: "Put a paper trade and live bot in app. I will start live with 50000 rupees right away").
Tested in claude/crypto-sma-squeeze-power-surge-test.md (tools/research/crypto_sma_squeeze.py, trades(..., wide=W, bb="both")):
ETH 5m 2020-26 at CoinDCX costs (0.075% a side): exit 2% apart +0.39R a trade, ~74 a year, worst run -127R; exit 6% apart +1.8R.

Rules (identical to the backtest engine):
  bars     5-minute candles (UTC), CoinDCX B-ETH_USDT futures. Indicators on completed bars only.
  squeeze  |SMA200 / SMA200 24 bars ago - 1| <= 0.20%, |SMA20 / SMA20 6 bars ago - 1| <= 0.10%, |SMA20 / SMA200 - 1| <= 0.20%
  setup    a FRESH close above both SMAs (long) / below both (short): the previous close was not
  BB walk  Bollinger(20, 2): the setup close is at / beyond the outer band in the trade's direction, the band width (4 x sd / SMA20) was
           in its lowest 20% of the last 480 bars at some bar in the last 10, and the width is rising on the setup bar
  entry    stop order at the setup bar's high x 1.00001 (long) / low x 0.99999 (short), valid the next 3 bars; cancelled if the stop side
           (the setup bar's low / high) trades first. Skipped when the stop is under 0.1% or over 4% of the entry (5-minute books:
           over 0.35%, from 12 Dec 2026).
  stop     the setup bar's other end, fixed (an exchange stop-market when live)
  exit     the whole position at the close of the first bar AFTER the fill bar where |SMA20 / SMA200 - 1| >= W (2% book; 6% book)
  one trade at a time per book; while in a trade new setups are ignored; a fill cancels the book's other pending entries
Fills are checked on 1-minute candles (and the forming minute, every 10 s) so a live entry is sent within seconds of the price crossing.
Paper books ("2%" and "6%"): Rs 50,000 each, risk 0.25% of equity a trade (position = risk / stop distance, at most 3 x equity),
0.15% cost a round trip, compounded.
LIVE (crypto_live.py mechanics, OFF by default): mirrors ONE book (2% by default) on CoinDCX futures: market order when the paper
entry fills, sized by risk (capital x risk % / stop distance, at most capital x leverage), an exchange stop-market at the stop, market
exit when the book exits. ETH only; one live crypto bot per coin (app.py)."""
from __future__ import annotations

import json
import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import numpy as np

import crypto_tb as ct
from crypto_live import LiveMirror

COIN = "ETH"
BAR = 300
F1, F2, G = 0.001, 0.002, 0.002
# 6 Dec 2026 (Amritpal: "ok let's increase average move to 0.3%", after claude/eth-squeeze-filters-test.md): on the 5-minute books the
# 200 SMA may move up to F2W over 2 hours when it moves WITH the trade (falling for a short, rising for a long); against the trade it
# stays <= F2. Test 2020-26: 2% book +26R/yr (live rule +29), 6% book +114R/yr (+116), a few more trades. 15-minute book unchanged.
F2W = 0.003
MINR, MAXR = 0.001, 0.04
# 12 Dec 2026 (Amritpal: "Yes", after claude/eth-squeeze-stop-cap-test.md): on the 5-minute books (2% and 6%) a setup whose stop is
# more than 0.35% from the entry is skipped. Stops of 0.3-0.5% lost about -1R a trade; cap chosen on 2020-22, then 2023 -> :
# 2% book +52 -> +69R a year, 6% book +164 -> +184R a year, worst runs a little shallower, ~20-30% fewer trades. 15m Q unchanged.
MAXR_5M = 0.0035
BBN, BWQ, SQLB, QTL = 20, 480, 10, 0.2
BOOKS = {"2%": 0.02, "6%": 0.06, "15m Q": 0.02}
# 5 Dec 2026 (Amritpal: "Let's try 1 and 2"): a third PAPER book - the same squeeze on 15-minute bars, setups only in the quiet
# hours (setup candle closing 19:00-12:59 UTC, about 6 am - midnight Melbourne), no Bollinger filter, out 2% apart.
# Backtest at CoinDCX costs 2021-26 (tools/research/crypto_sq_coins.py): +0.34R a trade, 55 a year, +19R a year, worst run -60R
# (the 5-minute live rules: +0.45R, 76 a year, +34R, worst run -127R). Paper only (live mirrors the 2% or 6% book).
TF = {"2%": 300, "6%": 300, "15m Q": 900}
QUIET = set(range(19, 24)) | set(range(0, 13))
LIVE_BOOKS = ("2%", "6%", "15m Q")   # 5 Dec 2026 (Amritpal: "Give me a tick mark multiple selection"): live may mirror several books
COST = 0.0015
CAP = 50000.0
RISK = 0.0025
MAXLEV = 3.0
TRADES_KEEP = 300
IST = timezone(timedelta(hours=5, minutes=30))
NEED = 200 + 24 + BWQ + SQLB + 5          # bars needed before the newest bar for every indicator


def _t(ts):
    return datetime.fromtimestamp(ts, IST).strftime("%d %b %H:%M")


def setup_at(o, h, l, c, i, bb=True):
    """-> None or dict(side, entry, stop, gap) for the bar i (needs i >= NEED). Same tests as crypto_sma_squeeze.trades(bb="both");
    bb=False (15-minute book): no Bollinger walk / squeeze test, so 230 bars are enough."""
    if i < (NEED if bb else 230) or i >= len(c):
        return None
    c = np.asarray(c, float)

    def sma(n, k):
        return c[k - n + 1:k + 1].mean()

    s200, s200b, s20, s20b, s20p, s200p = sma(200, i), sma(200, i - 24), sma(20, i), sma(20, i - 6), sma(20, i - 1), sma(200, i - 1)
    sl2 = s200 / s200b - 1
    if not (abs(sl2) <= (max(F2, F2W) if bb else F2) and abs(s20 / s20b - 1) <= F1 and abs(s20 / s200 - 1) <= G):
        return None
    hi, lo = max(s20, s200), min(s20, s200); ph, pl = max(s20p, s200p), min(s20p, s200p)
    side = 1 if c[i] > hi and not c[i - 1] > ph else -1 if c[i] < lo and not c[i - 1] < pl else 0
    if not side:
        return None
    if bb and abs(sl2) > F2 and not ((side < 0 and sl2 < 0) or (side > 0 and sl2 > 0)):
        return None                                   # beyond 0.20% only when the 200 SMA slopes with the trade
    if not bb:
        ent = h[i] * 1.00001 if side > 0 else l[i] * 0.99999; stp = l[i] if side > 0 else h[i]
        if not (MINR <= abs(ent - stp) / ent <= MAXR):
            return None
        return dict(side=side, entry=float(ent), stop=float(stp), gap=round(float(abs(s20 / s200 - 1)) * 100, 3))

    def bw(k):
        w = c[k - BBN + 1:k + 1]
        return 4 * w.std(ddof=1) / w.mean()

    sd = c[i - BBN + 1:i + 1].std(ddof=1)
    if not ((c[i] >= s20 + 2 * sd) if side > 0 else (c[i] <= s20 - 2 * sd)):
        return None
    if not bw(i) > bw(i - 1):
        return None
    sq = False
    for k in range(i - SQLB + 1, i + 1):
        W = np.array([bw(m) for m in range(k - BWQ + 1, k + 1)])
        if W[-1] <= np.quantile(W, QTL):
            sq = True; break
    if not sq:
        return None
    ent = h[i] * 1.00001 if side > 0 else l[i] * 0.99999; stp = l[i] if side > 0 else h[i]
    if not (MINR <= abs(ent - stp) / ent <= MAXR_5M):
        return None
    return dict(side=side, entry=float(ent), stop=float(stp), gap=round(float(abs(s20 / s200 - 1)) * 100, 3))


def gap_at(c, i):
    c = np.asarray(c, float)
    if i < 199:
        return None
    return abs(c[i - 19:i + 1].mean() / c[i - 199:i + 1].mean() - 1)


class Book:
    """one paper book - pure logic (tested by replaying 5-minute bars as 'minutes')."""

    def __init__(self, W, d=None, tf=300, quiet=False):
        self.W = W; self.tf = tf; self.quiet = quiet
        self.d = d or dict(pos=None, pend=[], trades=[], n=0, wins=0, equity=CAP, rsum=0.0)
        self.d.setdefault("setups", [])                                         # every setup and what became of it (journal)

    def _slog(self, p, status):
        for x in reversed(self.d["setups"][-20:]):
            if x["sbar"] == p["sbar"] and x["side"] == p["side"]:
                x["status"] = status; return


    def minute(self, ts, o, h, l, final=True):
        """events inside a minute (or a forming minute when final=False): pending cancels / fills, then the stop. -> list of events."""
        ev = []; D = self.d
        if D["pos"] is None:
            for p in list(D["pend"]):
                if ts >= p["exp"]:
                    D["pend"].remove(p); self._slog(p, "expired (no fill in 3 bars)"); continue
                s = p["side"]
                if (s > 0 and l <= p["stop"]) or (s < 0 and h >= p["stop"]):
                    if final:
                        D["pend"].remove(p); ev.append(("cancel", p)); self._slog(p, "cancelled (stop side traded first)")
                    continue
                if (s > 0 and h >= p["entry"]) or (s < 0 and l <= p["entry"]):
                    px = max(o, p["entry"]) if s > 0 else min(o, p["entry"])
                    eq = D["equity"]; rp = abs(px - p["stop"]) / px
                    notional = min(eq * RISK / rp, eq * MAXLEV) if rp > 0 else 0
                    D["pos"] = dict(side=s, entry=round(px, 2), stop=p["stop"], ets=int(ts), entry_t=_t(ts), fill_bar=ts // self.tf * self.tf,
                                    setup_t=p["setup_t"], sbar=p["sbar"], notional=round(notional, 2), eq0=eq, riskpct=rp)
                    self._slog(p, "filled")
                    for q in D["pend"]:
                        if q is not p:
                            self._slog(q, "dropped (another entry filled)")
                    D["pend"] = []; ev.append(("fill", D["pos"]))
                    break
        P = D["pos"]
        if P is not None and ((P["side"] > 0 and l <= P["stop"]) or (P["side"] < 0 and h >= P["stop"])):
            px = min(o, P["stop"]) if P["side"] > 0 else max(o, P["stop"])
            if ts == P["ets"] and ((P["side"] > 0 and o > P["stop"]) or (P["side"] < 0 and o < P["stop"])):
                px = P["stop"]
            ev.append(("stop", self.close(ts, px, "Stop (setup candle)")))
        return ev

    def bar_close(self, bt, o, h, l, c, i):
        """the bar (5 or 15 minutes) starting at bt (index i in the arrays) has closed. -> list of events."""
        BAR = self.tf
        ev = []; D = self.d; P = D["pos"]
        if P is not None:
            if bt > P["fill_bar"]:
                g = gap_at(c, i)
                if g is not None and g >= self.W:
                    ev.append(("exit", self.close(bt + BAR - 1, float(c[i]), f"20/200 {self.W * 100:g}% apart")))
            return ev
        if bt <= D.get("xbar", -1):
            return ev
        if self.quiet and datetime.fromtimestamp(bt + BAR, timezone.utc).hour not in QUIET:
            return ev
        s = setup_at(o, h, l, c, i, bb=self.tf == 300)
        if s:
            p = dict(s, setup_t=_t(bt + BAR), sbar=bt, exp=bt + 4 * BAR)
            D["pend"].append(p); ev.append(("setup", p))
            D["setups"] = (D["setups"] + [dict(sbar=bt, t=_t(bt + BAR), side=s["side"], entry=round(s["entry"], 2), stop=s["stop"], gap=s["gap"], status="waiting")])[-500:]
        return ev

    def close(self, ts, px, why):
        D = self.d; P = D["pos"]
        mv = P["side"] * (px / P["entry"] - 1)
        pnl = P["notional"] * (mv - COST); r = pnl / (P["eq0"] * RISK) if P["eq0"] else 0
        D["equity"] = round(D["equity"] + pnl, 2); D["rsum"] = round(D["rsum"] + r, 3)
        t = dict(side="BUY" if P["side"] > 0 else "SELL", entry=P["entry"], entry_t=P["entry_t"], ets=P["ets"], stop=P["stop"], exit=round(float(px), 2),
                 exit_t=_t(ts), xts=int(ts), why=why, pct=round(mv * 100, 2), R=round(r, 2), pnl=round(pnl, 0), setup_t=P.get("setup_t"),
                 sbar=P.get("sbar"), notional=P.get("notional"), live=P.get("live"))
        D["trades"] = (D["trades"] + [t])[-TRADES_KEEP:]
        D["n"] += 1; D["wins"] += pnl > 0; D["pos"] = None; D["xbar"] = int(ts) // self.tf * self.tf
        return t


class CryptoSQ(LiveMirror):
    LIVE_NAME = "ETH squeeze"

    def __init__(self, data_dir, log=lambda ev, **kw: None, alert=None, dcx=None):
        self.dir = os.path.join(data_dir, "crypto_sq"); os.makedirs(self.dir, exist_ok=True)
        self.path = os.path.join(self.dir, "state.json")
        self.log, self.alert = log, alert
        self.dcx = dcx or ct.DCX()
        self.lock = threading.Lock(); self.thread = None
        self.last_error = None; self.last_run = None
        self.bars = None; self.price = None; self.gap = None
        try:
            self.st = json.load(open(self.path))
        except Exception:  # noqa: BLE001
            self.st = dict(start=None, books={}, notes=[])

    def _save(self):
        tmp = self.path + ".tmp"; json.dump(self.st, open(tmp, "w")); os.replace(tmp, self.path)

    def note(self, txt, push=False):
        self.st["notes"] = (self.st.get("notes") or [])[-120:] + [f"{datetime.now(IST):%d %b %H:%M} {txt}"]
        if push and self.alert:
            try:
                self.alert(txt)
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- live config (capital, risk %, leverage, which book)
    def _lcfg(self, coin):
        c = self.st.setdefault("live", {}).setdefault(coin, dict(on=False, inr=50000, lev=3, risk=0.25, book="2%"))
        if not c.get("books"):
            c["books"] = [c.get("book") or "2%"]
        c["book"] = c["books"][0]                                               # older app versions read one book
        return c

    # 5 Dec 2026: COMBINED live mirror. CoinDCX holds ONE net position per coin, so every ticked book is a "leg" of it:
    #  - a ticked book's paper fill  -> a market order of that leg's own risk-sized quantity (adds to / nets against the position)
    #  - that book's paper stop / exit -> a market order taking just that leg's quantity back out (reconciled to the remaining legs)
    #  - the CoinDCX stop-market sits at the FARTHEST stop of the legs on the position's side (a safety net if the server is down);
    #    nearer leg stops are run by the bot on 1-minute data (checked every 10 s)
    #  - CoinDCX flat while legs are recorded (its stop filled, or closed by hand) -> the legs are cleared, never re-opened
    def _legs(self):
        if "legs" not in self.st:                                               # a position opened by the single-book version -> one leg
            lp = (self.st.get("lpos") or {}).get(COIN); b = ((self.st.get("live") or {}).get(COIN) or {}).get("book") or "2%"
            self.st["legs"] = {b: dict(side=lp["side"], qty=lp["qty"], stop=lp["stop"], entry=lp.get("avg"), t=lp.get("t"))} if lp else {}
        return self.st["legs"]

    def _net(self):
        return round(sum(L["side"] * L["qty"] for L in self._legs().values()), 3)

    def _exch(self):
        p = self.dcx.position(ct.PAIRS[COIN])
        return p, (float(p.get("active_pos") or 0) if p else 0.0)

    def _sync(self, p):
        """CoinDCX stop at the farthest stop of the legs on the net side; the app's lpos summary."""
        net = self._net(); L = [x for x in self._legs().values() if x["side"] * net > 0]
        if not p or not L or abs(net) < 0.001:
            self._lpos().pop(COIN, None); return
        st = self._rd(COIN, min(x["stop"] for x in L) if net > 0 else max(x["stop"] for x in L))
        old = (self._lpos().get(COIN) or {}).get("stop")
        if st != old:
            try:
                self.dcx.set_stop(p["id"], st)
            except Exception as ex:  # noqa: BLE001
                # 19 Dec 2026 (audit): keep the last stop CoinDCX accepted, so the next check (every 5 min) tries again
                self.note(f"LIVE ERROR setting the CoinDCX stop: {str(ex)[:160]} - retrying; set it in the CoinDCX app if it persists", push=True)
                st = old
        self._lpos()[COIN] = dict(side=1 if net > 0 else -1, qty=abs(net), id=p["id"], avg=p.get("avg_price"), stop=st, t=int(time.time()),
                                  legs={k: dict(side="BUY" if x["side"] > 0 else "SELL", qty=x["qty"], stop=x["stop"]) for k, x in self._legs().items()})

    def _order(self, side, q, lev):
        q = round(abs(q), 3)
        if q >= 0.001:
            self.dcx.market(ct.PAIRS[COIN], "buy" if side > 0 else "sell", q, lev)
            time.sleep(2)

    def set_live(self, coin, on, inr=None, lev=None, risk=None, book=None, books=None):
        """inr = the capital the risk % is taken from (not a fixed Rs a trade); lev = the most leverage a position may use."""
        if coin != COIN:
            raise ValueError("ETH only")
        with self.lock:
            c = self._lcfg(coin)
            if inr is not None:
                if not (5000 <= inr <= ct.MAX_INR):
                    raise ValueError(f"capital Rs 5,000 - {ct.MAX_INR:,}")
                c["inr"] = int(inr)
            if lev is not None:
                if not (1 <= lev <= ct.MAX_LEV):
                    raise ValueError(f"leverage 1 - {ct.MAX_LEV}")
                c["lev"] = int(lev)
            if risk is not None:
                if not (0.05 <= risk <= 1.0):
                    raise ValueError("risk 0.05% - 1% of capital a trade")
                c["risk"] = round(float(risk), 3)
            if books is None and book is not None:
                books = [book]
            if books is not None:
                books = [b for b in LIVE_BOOKS if b in books]
                if not books:
                    raise ValueError("tick at least one book")
                c["books"] = books; c["book"] = books[0]                      # an unticked book's open leg is still closed by its own exit
            if on and not self.dcx.has_keys():
                raise ValueError("add the CoinDCX API key on the server first (deploy/coindcx_keys.sh)")
            c["on"] = bool(on)
            self.note(f"LIVE {'ON' if on else 'OFF'}: capital Rs {c['inr']:,}, risk {c['risk']}% a trade (about Rs {c['inr'] * c['risk'] / 100:,.0f}), "
                      f"up to {c['lev']}x, mirrors: {', '.join(c['books'])}" + ("; joins at the next entry" if on else "; an open CoinDCX position keeps its stop there"))
            self._save()
            return dict(c)

    def _size(self, px, stop):
        """-> (qty, leverage, notional Rs, why). 13 Dec 2026 (Amritpal: option 2 - "fill what's left"): every live leg shares ONE
        CoinDCX wallet, so the legs together stay within capital x leverage. A book whose full size no longer fits takes what is left
        (less 3% for fees) instead of being refused by CoinDCX (the 12 Dec 6% leg: 2 x Rs 78.5k on Rs 50k at 3x)."""
        c = self._lcfg(COIN)
        fx = self.dcx.usdtinr() or 90.0
        rp = abs(px - stop) / px
        full = min(c["inr"] * c["risk"] / 100 / rp, c["inr"] * c["lev"])
        used = sum(abs(float(L.get("qty") or 0)) * float(L.get("entry") or px) for L in self._legs().values()) * fx
        room = max(0.0, c["inr"] * c["lev"] * 0.97 - used)
        notional = min(full, room)
        q, why = ct.size_qty(notional, fx, px, COIN)
        if notional < full and q >= 0.001:
            why = f"cut to the wallet room left by the other book(s): Rs {notional:,.0f} of Rs {full:,.0f}"
        elif q < 0.001 and room < full:
            why = f"no wallet room left (other books use Rs {used:,.0f} of Rs {c['inr'] * c['lev']:,.0f})"
        return q, c["lev"], notional, why

    def _leg_open(self, k, side, px, stop, ts):
        """a ticked book's paper entry filled -> its live leg. True when the order went through."""
        c = self._lcfg(COIN)
        if not c.get("on") or k not in c["books"] or k in self._legs():
            return False
        if time.time() - ts > 120:                         # never chase an entry more than 2 minutes old
            self.note(f"LIVE ({k}): the paper entry was {int((time.time() - ts) / 60)} min ago (server catch-up) - no live order", push=True)
            return False
        if self.price is not None and ((side > 0 and self.price <= stop) or (side < 0 and self.price >= stop)):
            self.note(f"LIVE ({k}): no order - the price is already through the stop", push=True); return False
        try:
            q, lev, notional, why = self._size(px, stop)
            if q < 0.001:
                self.note(f"LIVE ({k}): no order - {why}", push=True); return False
            p, act = self._exch()
            if self._legs() and abs(act) < 0.001:
                self.note("LIVE: CoinDCX is flat while legs were recorded (its stop filled or it was closed by hand) - legs cleared", push=True)
                self._legs().clear()
            self._order(side, q, lev)
            self._legs()[k] = dict(side=side, qty=q, stop=float(stop), entry=round(px, 2), t=int(time.time()))   # 19 Dec 2026: recorded first
            p, act = self._exch()
            if abs(act - self._net()) >= 0.001:
                self.note(f"LIVE ({k}): CoinDCX shows {act:+.3f} ETH but the legs add up to {self._net():+.3f} - check the CoinDCX app", push=True)
            self._sync(p)
            self.note(f"LIVE ({k}): {'bought' if side > 0 else 'sold'} {q} ETH on CoinDCX (about Rs {notional:,.0f}, {lev}x"
                      f"{'; ' + why if why and why.startswith('cut') else ''}); "
                      f"position now {act:+.3f} ETH, CoinDCX stop ${(self._lpos().get(COIN) or {}).get('stop', 0):,.2f}", push=True)
            return True
        except Exception as ex:  # noqa: BLE001
            try:
                msg = self.dcx.explain(ex) if hasattr(self.dcx, "explain") else str(ex)[:180]
            except Exception:  # noqa: BLE001
                msg = str(ex)[:180]
            self.note(f"LIVE ERROR ({k}): {msg} - check the CoinDCX app", push=True)
            return False

    def _leg_close(self, k, why):
        """that book's paper trade closed -> take its leg out of the CoinDCX position (never re-opens a position CoinDCX already closed)."""
        if k not in self._legs():
            return
        c = self._lcfg(COIN)
        try:
            p, act = self._exch()
            if abs(act) < 0.001:
                self._legs().clear(); self._lpos().pop(COIN, None)
                self.note(f"LIVE ({k}): CoinDCX already flat ({why}) - live is flat", push=True); return
            L = self._legs().pop(k)
            want = self._net(); delta = want - act
            try:
                if abs(want) < 0.001:
                    self.dcx.exit(p["id"]); time.sleep(2)
                elif abs(delta) >= 0.001:
                    self._order(1 if delta > 0 else -1, delta, c.get("lev", 1))
            except Exception:
                # 19 Dec 2026 (audit): the leg stays recorded until its close goes through (retried every minute by _live_check)
                first = not L.get("close_pending")
                L.update(close_pending=why, cp_at=time.time()); self._legs()[k] = L
                if first:
                    self.note(f"LIVE ({k}): closing the leg failed - retrying every minute; check the CoinDCX app", push=True)
                raise
            p, act = self._exch()
            self._sync(p) if abs(act) >= 0.001 else self._lpos().pop(COIN, None)
            self.note(f"LIVE ({k}): leg closed on CoinDCX ({why}); position now {act:+.3f} ETH", push=True)
        except Exception as ex:  # noqa: BLE001
            self.note(f"LIVE ERROR closing the {k} leg: {str(ex)[:180]} - check the CoinDCX app")

    def live_holds(self, coin):
        return coin == COIN and bool(self._legs())

    def _live_check(self, coin):
        """every 5 minutes: CoinDCX flat while legs are recorded -> clear them (its stop filled, or closed by hand); the CoinDCX stop is
        re-checked. 19 Dec 2026 (audit): a leg whose close failed is retried once a minute."""
        if not self._legs() or not self.dcx.has_keys():
            return
        for k, L in list(self._legs().items()):
            if L.get("close_pending") and time.time() - L.get("cp_at", 0) >= 60:
                L["cp_at"] = time.time(); self._leg_close(k, L["close_pending"])
        if not self._legs() or time.time() - self.st.get("lchk", 0) < 300:
            return
        self.st["lchk"] = time.time()
        try:
            p, act = self._exch()
        except Exception:  # noqa: BLE001
            return
        if abs(act) < 0.001:
            self._legs().clear(); self._lpos().pop(COIN, None)
            self.note("LIVE: no position on CoinDCX any more (its stop filled, or closed by hand) - live is flat until the next entry", push=True)
        else:
            self._sync(p)                                    # 19 Dec 2026: re-places a CoinDCX stop that was refused earlier

    # ---------------------------------------------------------------- data
    def _load_bars(self, now):
        rows = self.dcx.candles(ct.PAIRS[COIN], "5", now - 3 * 86400 - 3600, now)
        rows = [r for r in rows if r[0] + BAR <= now - 2]                       # completed bars only (CoinDCX includes the forming one)
        if not rows:
            return
        self.bars = dict(t=[int(r[0]) for r in rows], o=[r[1] for r in rows], h=[r[2] for r in rows], l=[r[3] for r in rows], c=[r[4] for r in rows])

    def _book(self, k):
        return Book(BOOKS[k], self.st["books"].setdefault(k, Book(BOOKS[k]).d), tf=TF[k], quiet=TF[k] == 900)

    def _events(self, k, ev):
        main = k in self._lcfg(COIN)["books"] or k in self._legs()
        for kind, x in ev:
            if kind == "setup":
                self.note(f"{k} book: setup - {'buy' if x['side'] > 0 else 'sell'} stop ${x['entry']:,.2f}, stop-loss ${x['stop']:,.2f} "
                          f"({abs(x['entry'] - x['stop']) / x['entry'] * 100:.2f}%), valid 3 bars (20/200 {x['gap']}% apart)", push=main)
            elif kind == "cancel":
                self.note(f"{k} book: {'buy' if x['side'] > 0 else 'sell'} at ${x['entry']:,.2f} cancelled - the stop side traded first")
            elif kind == "fill":
                self.note(f"{k} book: paper {'long' if x['side'] > 0 else 'short'} at ${x['entry']:,.2f}, stop ${x['stop']:,.2f}, "
                          f"size about Rs {x['notional']:,.0f}", push=main)
                if self._leg_open(k, x["side"], x["entry"], x["stop"], x["ets"]):
                    x["live"] = True; x["live_qty"] = self._legs()[k]["qty"]; x["live_avg"] = (self._lpos().get(COIN) or {}).get("avg")
            elif kind in ("stop", "exit"):
                self.note(f"{k} book: closed at ${x['exit']:,.2f} ({x['why']}) {x['pct']:+.2f}% = {x['R']:+.2f}R, Rs {x['pnl']:+,.0f}", push=main)
                self._leg_close(k, x["why"])

    def _pass(self):
        now = int(time.time())
        if not self.st.get("start"):
            self.st["start"] = datetime.now(IST).strftime("%d %b %Y %H:%M IST")
            self.st["books"] = {k: Book(W).d for k, W in BOOKS.items()}
            self.st["last_min"] = now // 60 * 60 - 60
            self.st["last_bar"] = now // BAR * BAR - BAR
            self.note("Paper ETH squeeze started (5-minute, 20/200 SMA squeeze + Bollinger walk, candle stop; books exit at 2% and 6% apart).")
        if not self._close_bars(self.st["last_min"] + 60, now):
            return
        done_min = now // 60 * 60 - 60
        t0 = self.st["last_min"] + 60
        if t0 < now - 6 * 3600:
            self.note("Gap in minute data (server off?) - resumed with the last 6 hours"); t0 = (now - 6 * 3600) // 60 * 60
        rows = [r for r in self.dcx.candles(ct.PAIRS[COIN], "1", t0, now) if int(r[0]) >= t0] if t0 <= now else []
        for (ts, o, h, l, c) in rows:
            ts = int(ts)
            if not self._close_bars(ts, now):                                   # every bar that ended before this minute is closed first
                break
            final = ts <= done_min
            for k in BOOKS:
                self._events(k, self._book(k).minute(ts, o, h, l, final))
            self.price = c
            if not final:
                break
            self.st["last_min"] = ts
        self._close_bars(self.st["last_min"] + 60, now)
        self._live_check(COIN)

    def _close_bars(self, upto, now):
        """close (in order) every 5-minute bar that ended at or before `upto`. False = data not ready yet (stop for this pass)."""
        while self.st["last_bar"] + 2 * BAR <= upto and self.st["last_bar"] + 2 * BAR <= now - 2:
            bt = self.st["last_bar"] + BAR
            if not self.bars or self.bars["t"][-1] < bt:
                self._load_bars(now)
            B = self.bars
            if not B or bt not in B["t"]:
                if now - (bt + BAR) < 600:
                    return False                                                # CoinDCX has not published it yet - retry in 10 s
                self.note(f"5-minute bar {_t(bt)} missing from CoinDCX candles - skipped"); self.st["last_bar"] = bt; continue
            i = B["t"].index(bt)
            self.gap = gap_at(B["c"], i)
            for k in BOOKS:
                if TF[k] == 300:
                    self._events(k, self._book(k).bar_close(bt, B["o"], B["h"], B["l"], B["c"], i))
                elif (bt + BAR) % TF[k] == 0:                                   # a 15-minute bar ends with this 5-minute bar
                    Q = self._agg(TF[k], bt + BAR)
                    if Q:
                        self._events(k, self._book(k).bar_close(Q["t"][-1], Q["o"], Q["h"], Q["l"], Q["c"], len(Q["c"]) - 1))
            self.st["last_bar"] = bt
        return True

    def _agg(self, tf, upto):
        """complete tf-second bars built from the loaded 5-minute bars, the last one ending at `upto` (None if any part is missing)."""
        B = self.bars; k = tf // BAR; out = dict(t=[], o=[], h=[], l=[], c=[]); pos = {t: j for j, t in enumerate(B["t"])}
        t0 = (B["t"][0] + tf - 1) // tf * tf
        for st in range(t0, upto, tf):
            js = [pos.get(st + m * BAR) for m in range(k)]
            if any(j is None for j in js):
                if st + tf == upto:
                    return None
                continue
            out["t"].append(st); out["o"].append(B["o"][js[0]]); out["h"].append(max(B["h"][j] for j in js))
            out["l"].append(min(B["l"][j] for j in js)); out["c"].append(B["c"][js[-1]])
        return out if out["t"] and out["t"][-1] + tf == upto else None

    def run_once(self):
        with self.lock:
            try:
                self._pass(); self.last_error = None
            except Exception as ex:  # noqa: BLE001
                self.last_error = f"{type(ex).__name__}: {str(ex)[:200]}"
            self.last_run = datetime.now(IST).strftime("%d %b %H:%M:%S")
            self._save()

    def status(self):
        books = {}
        for k, D in (self.st.get("books") or {}).items():
            P = D.get("pos"); pos = None
            if P:
                pos = dict(P, side="BUY" if P["side"] > 0 else "SELL",
                           open_pct=round(P["side"] * (self.price / P["entry"] - 1) * 100, 2) if self.price else None)
            books[k] = dict(pos=pos, pend=[dict(p, side="BUY" if p["side"] > 0 else "SELL", until=_t(p["exp"])) for p in D.get("pend") or []],
                            trades=list(reversed(D.get("trades") or []))[:60], n=D.get("n", 0), wins=D.get("wins", 0), equity=D.get("equity", CAP),
                            ret_pct=round((D.get("equity", CAP) / CAP - 1) * 100, 2), rsum=D.get("rsum", 0),
                            setups=[dict(x, side="BUY" if x["side"] > 0 else "SELL") for x in reversed((D.get("setups") or [])[-100:])])
        return dict(start=self.st.get("start"), coin=COIN, price=self.price, gap_pct=None if self.gap is None else round(self.gap * 100, 3),
                    rules="ETH 5-minute: 20 & 200 SMA flat (the 200 may slope up to 0.3% over 2h with the trade) and within 0.2%, a fresh close beyond both AND beyond the Bollinger band after a "
                          "squeeze that is widening; stop-entry past the setup candle (3 bars), stop at its other end, out when the 20/200 are "
                          "2% (or 6%) apart; a third paper book runs the same squeeze on 15-minute bars in the quiet hours (6 am - midnight Melbourne) "
                          "without the Bollinger test", capital=CAP, risk_pct=RISK * 100, cost_pct=COST * 100, books=books,
                    notes=(self.st.get("notes") or [])[-40:], last_run=self.last_run, last_error=self.last_error, legs=self._legs(), **self.live_status())

    def loop(self):
        while True:
            self.run_once(); time.sleep(10)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self.loop, daemon=True); self.thread.start()
