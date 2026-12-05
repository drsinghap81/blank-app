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
           (the setup bar's low / high) trades first. Skipped when the stop is under 0.1% or over 4% of the entry.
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
MINR, MAXR = 0.001, 0.04
BBN, BWQ, SQLB, QTL = 20, 480, 10, 0.2
BOOKS = {"2%": 0.02, "6%": 0.06, "15m Q": 0.02}
# 5 Dec 2026 (Amritpal: "Let's try 1 and 2"): a third PAPER book - the same squeeze on 15-minute bars, setups only in the quiet
# hours (setup candle closing 19:00-12:59 UTC, about 6 am - midnight Melbourne), no Bollinger filter, out 2% apart.
# Backtest at CoinDCX costs 2021-26 (tools/research/crypto_sq_coins.py): +0.34R a trade, 55 a year, +19R a year, worst run -60R
# (the 5-minute live rules: +0.45R, 76 a year, +34R, worst run -127R). Paper only (live mirrors the 2% or 6% book).
TF = {"2%": 300, "6%": 300, "15m Q": 900}
QUIET = set(range(19, 24)) | set(range(0, 13))
LIVE_BOOKS = ("2%", "6%")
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
    if not (abs(s200 / s200b - 1) <= F2 and abs(s20 / s20b - 1) <= F1 and abs(s20 / s200 - 1) <= G):
        return None
    hi, lo = max(s20, s200), min(s20, s200); ph, pl = max(s20p, s200p), min(s20p, s200p)
    side = 1 if c[i] > hi and not c[i - 1] > ph else -1 if c[i] < lo and not c[i - 1] < pl else 0
    if not side:
        return None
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
    if not (MINR <= abs(ent - stp) / ent <= MAXR):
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
        return self.st.setdefault("live", {}).setdefault(coin, dict(on=False, inr=50000, lev=3, risk=0.25, book="2%"))

    def set_live(self, coin, on, inr=None, lev=None, risk=None, book=None):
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
            if book is not None:
                if book not in LIVE_BOOKS:
                    raise ValueError("book 2% or 6% (the 15-minute book is paper only)")
                if book != c.get("book") and COIN in self._lpos():
                    raise ValueError("a live position is open - change the book after it closes")
                c["book"] = book
            if on and not self.dcx.has_keys():
                raise ValueError("add the CoinDCX API key on the server first (deploy/coindcx_keys.sh)")
            c["on"] = bool(on)
            self.note(f"LIVE {'ON' if on else 'OFF'}: capital Rs {c['inr']:,}, risk {c['risk']}% a trade (about Rs {c['inr'] * c['risk'] / 100:,.0f}), "
                      f"up to {c['lev']}x, mirrors the {c['book']} book" + ("; joins at the next entry" if on else "; an open CoinDCX position keeps its stop there"))
            self._save()
            return dict(c)

    def _size(self, px, stop):
        """-> (qty, leverage, notional Rs, why)"""
        c = self._lcfg(COIN)
        fx = self.dcx.usdtinr() or 90.0
        rp = abs(px - stop) / px
        notional = min(c["inr"] * c["risk"] / 100 / rp, c["inr"] * c["lev"])
        q, why = ct.size_qty(notional, fx, px, COIN)
        return q, c["lev"], notional, why

    def _live_open(self, coin, side, px, stop, ts=None):
        """risk-based size (not the base class's fixed Rs a trade)."""
        c = self._lcfg(coin)
        if not c.get("on") or coin in self._lpos():
            return
        if ts is not None and time.time() - ts > 120:      # a 5-minute system: never chase an entry more than 2 minutes old
            self.note(f"LIVE: the paper entry was {int((time.time() - ts) / 60)} min ago (server catch-up) - no live order", push=True)
            return
        try:
            q, lev, notional, why = self._size(px, stop)
            if q < 0.001:
                self.note(f"LIVE: no order - {why}", push=True); return
            if (side > 0 and self.price is not None and self.price <= stop) or (side < 0 and self.price is not None and self.price >= stop):
                self.note("LIVE: no order - the price is already through the stop", push=True); return
            self.dcx.market(ct.PAIRS[coin], "buy" if side > 0 else "sell", q, lev)
            time.sleep(2)
            p = self.dcx.position(ct.PAIRS[coin])
            if p and abs(float(p.get("active_pos") or 0)) > 0:
                st = self._rd(coin, stop)
                self.dcx.set_stop(p["id"], st)
                self._lpos()[coin] = dict(side=side, qty=q, id=p["id"], avg=p.get("avg_price"), stop=st, t=int(time.time()))
                self.note(f"LIVE: {'bought' if side > 0 else 'sold'} {q} ETH on CoinDCX at ~${float(p.get('avg_price') or px):,.2f} "
                          f"(about Rs {notional:,.0f}, {lev}x), stop-market ${st:,.2f}", push=True)
            else:
                self.note("LIVE: order sent but no position seen on CoinDCX - check the CoinDCX app", push=True)
        except Exception as ex:  # noqa: BLE001
            try:
                msg = self.dcx.explain(ex) if hasattr(self.dcx, "explain") else str(ex)[:180]
            except Exception:  # noqa: BLE001
                msg = str(ex)[:180]
            self.note(f"LIVE ERROR: {msg} - check the CoinDCX app", push=True)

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
        main = self._lcfg(COIN).get("book", "2%") == k
        for kind, x in ev:
            if kind == "setup":
                self.note(f"{k} book: setup - {'buy' if x['side'] > 0 else 'sell'} stop ${x['entry']:,.2f}, stop-loss ${x['stop']:,.2f} "
                          f"({abs(x['entry'] - x['stop']) / x['entry'] * 100:.2f}%), valid 3 bars (20/200 {x['gap']}% apart)", push=main)
            elif kind == "cancel":
                self.note(f"{k} book: {'buy' if x['side'] > 0 else 'sell'} at ${x['entry']:,.2f} cancelled - the stop side traded first")
            elif kind == "fill":
                self.note(f"{k} book: paper {'long' if x['side'] > 0 else 'short'} at ${x['entry']:,.2f}, stop ${x['stop']:,.2f}, "
                          f"size about Rs {x['notional']:,.0f}", push=main)
                if main:
                    self._live_open(COIN, x["side"], x["entry"], x["stop"], x["ets"])
                    if COIN in self._lpos():
                        x["live"] = True; x["live_qty"] = self._lpos()[COIN].get("qty"); x["live_avg"] = self._lpos()[COIN].get("avg")
            elif kind in ("stop", "exit"):
                self.note(f"{k} book: closed at ${x['exit']:,.2f} ({x['why']}) {x['pct']:+.2f}% = {x['R']:+.2f}R, Rs {x['pnl']:+,.0f}", push=main)
                if main:
                    (self._live_after_stop if kind == "stop" else lambda c: self._live_close(c, x["why"]))(COIN)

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
                    rules="ETH 5-minute: 20 & 200 SMA flat and within 0.2%, a fresh close beyond both AND beyond the Bollinger band after a "
                          "squeeze that is widening; stop-entry past the setup candle (3 bars), stop at its other end, out when the 20/200 are "
                          "2% (or 6%) apart; a third paper book runs the same squeeze on 15-minute bars in the quiet hours (6 am - midnight Melbourne) "
                          "without the Bollinger test", capital=CAP, risk_pct=RISK * 100, cost_pct=COST * 100, books=books,
                    notes=(self.st.get("notes") or [])[-40:], last_run=self.last_run, last_error=self.last_error, **self.live_status())

    def loop(self):
        while True:
            self.run_once(); time.sleep(10)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self.loop, daemon=True); self.thread.start()
