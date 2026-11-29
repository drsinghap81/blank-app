"""Kalman Breakout Bands paper book, BUY ONLY, on BTC / ETH with CoinDCX futures prices (29 Nov 2026, Amritpal: "yes, test kalman bands
buy on BTC and ETH" - claude/tradingview-scripts-donchian-seykota-kalman-test.md: BTC +33%/yr since 2016, fall -17%; ETH +17%/yr).

Rules (tools/research/kalman_bands_test.py, the AIBitcoinTrend script as written):
  bars      daily, UTC days (close 05:30 IST), CoinDCX daily candles
  filter    2-state Kalman filter of the close (Q 0.02 / 0.001, R 200); bands = Kalman +/- 2.6 x SMA100 |close - Kalman|
  signal    BUY when the daily close moves above the upper band (it was not above it the day before); known at the close
  entry     at the next day's open (its first minute's open)
  stop      the signal day's low - 3 x ATR(100); after each later day: max(stop, that day's low - 3 x ATR(100)); checked minute by
            minute, filled at the stop or at the minute's open if it gapped through. No target, no short side.
Paper only: notional Rs 1,00,000 per coin, compounded, 0.15% cost a round trip. Starts flat and takes the first NEW signal."""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import crypto_tb as ct
from crypto_live import LiveMirror

BAR = 86400
BAND, ATRM, LOOK = 2.6, 3.0, 100
COST = 0.0015
CAP = 100000.0
TRADES_KEEP = 300
IST = timezone(timedelta(hours=5, minutes=30))


def kalman(c, qp=0.02, qv=0.001, R=200.0):
    xp, xv = c[0], 0.0; p00, p01, p10, p11 = 1.0, 0.0, 0.0, 1.0; out = []
    for x in c:
        pp = xp + xv; vp = xv
        a00 = p00 + p10; a01 = p01 + p11; a10 = p10; a11 = p11
        q00 = a00 + a01 + qp; q01 = a01; q10 = a10 + a11; q11 = a11 + qv
        y = x - pp; s_ = q00 + R; k0 = q00 / s_; k1 = q10 / s_
        xp = pp + k0 * y; xv = vp + k1 * y
        p00 = (1 - k0) * q00; p01 = (1 - k0) * q01; p10 = -k1 * q00 + q10; p11 = -k1 * q01 + q11
        out.append(xp)
    return out


def bands(h, l, c):
    """-> (signal list: 1 on a close that moves above the upper band, upper band, ATR(100)) per day."""
    n = len(c); k = kalman(c); up = [None] * n; atr = [0.0] * n; sig = [0] * n
    for i in range(n):
        pc = c[i - 1] if i else c[0]
        tr = max(h[i] - l[i], abs(h[i] - pc), abs(l[i] - pc)) if i else h[i] - l[i]
        atr[i] = tr if i == 0 else atr[i - 1] + (tr - atr[i - 1]) / LOOK
        if i >= LOOK - 1:
            mae = sum(abs(c[j] - k[j]) for j in range(i - LOOK + 1, i + 1)) / LOOK
            up[i] = k[i] + BAND * mae
    for i in range(1, n):
        if up[i] is not None and up[i - 1] is not None and c[i] > up[i] and not c[i - 1] > up[i - 1]:
            sig[i] = 1
    return sig, up, atr


def _t(ts):
    return datetime.fromtimestamp(ts, IST).strftime("%d %b %H:%M")


class CryptoKB(LiveMirror):
    LIVE_NAME = "Kalman Bands"

    def __init__(self, data_dir, log=lambda ev, **kw: None, alert=None, dcx=None):
        self.dir = os.path.join(data_dir, "crypto_kb"); os.makedirs(self.dir, exist_ok=True)
        self.path = os.path.join(self.dir, "state.json")
        self.log, self.alert = log, alert
        self.dcx = dcx or ct.DCX()
        self.lock = threading.Lock(); self.thread = None
        self.last_error = None; self.last_run = None
        self.bars = {}; self.price = {}
        try:
            self.st = json.load(open(self.path))
        except Exception:  # noqa: BLE001
            self.st = dict(start=None, coins={}, notes=[])

    def _save(self):
        tmp = self.path + ".tmp"; json.dump(self.st, open(tmp, "w")); os.replace(tmp, self.path)

    def note(self, txt, push=False):
        self.st["notes"] = (self.st.get("notes") or [])[-80:] + [f"{datetime.now(IST):%d %b %H:%M} {txt}"]
        if push and self.alert:
            try:
                self.alert(txt)
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- data
    def _bars(self, coin, need_to):
        """completed UTC days up to and including the day starting at need_to (CoinDCX daily candles since 2021)."""
        B = self.bars.get(coin)
        if B and B["t"] and B["t"][-1] >= need_to:
            return B
        now = int(time.time()); rows = []
        for k in range(5, 0, -1):
            rows += self.dcx.candles(ct.PAIRS[coin], "1D", now - k * 400 * 86400, now - (k - 1) * 400 * 86400)
        g = {}
        for (ts, o, h, l, c) in sorted(set(rows)):
            ts, o, h, l, c = int(ts), float(o), float(h), float(l), float(c)
            b = ts // BAR * BAR
            if b + BAR <= now:
                g[b] = (o, h, l, c)
        ts = sorted(g)
        B = dict(t=ts, o=[g[b][0] for b in ts], h=[g[b][1] for b in ts], l=[g[b][2] for b in ts], c=[g[b][3] for b in ts])
        B["sig"], B["up"], B["atr"] = bands(B["h"], B["l"], B["c"])
        self.bars[coin] = B
        return B

    # ---------------------------------------------------------------- book
    def _close(self, C, ts, px, why):
        p = C["pos"]; pct = p["side"] * (px / p["entry"] - 1) - COST
        C["equity"] = round(C["equity"] * (1 + pct), 2)
        C["trades"] = (C["trades"] + [dict(side="BUY" if p["side"] > 0 else "SELL", entry=p["entry"], entry_t=p["entry_t"], exit=round(px, 2),
                                           exit_t=_t(ts), why=why, pct=round(pct * 100, 2))])[-TRADES_KEEP:]
        C["n"] += 1; C["wins"] += pct > 0; C["pos"] = None
        return pct

    def _bar_close(self, coin, C, bar_t, ts, o):
        """the UTC day starting at bar_t has closed; trail the stop with it, then act on its signal at the next day's open o."""
        B = self._bars(coin, bar_t)
        if bar_t not in B["t"]:
            self.note(f"{coin}: daily candle {_t(bar_t)} missing from CoinDCX - no action"); return
        i = B["t"].index(bar_t)
        C["ut_stop"] = round(B["up"][i], 2) if B["up"][i] is not None else None
        C["ut_side"] = "above" if B["up"][i] is not None and B["c"][i] > B["up"][i] else "below"; C["last_bar"] = bar_t
        p = C["pos"]
        if p:
            ns = B["l"][i] - ATRM * B["atr"][i]
            if ns > p["stop"]:
                p["stop"] = round(ns, 2)
                self._live_stop(coin, p["stop"])
            return
        if not B["sig"][i]:
            return
        stp = B["l"][i] - ATRM * B["atr"][i]
        if o <= stp:
            self.note(f"{coin} Kalman BUY: opened ${o:,.2f}, already below the stop ${stp:,.2f} - skipped"); return
        C["pos"] = dict(side=1, entry=round(o, 2), entry_t=_t(ts), stop=round(stp, 2), signal_bar=_t(bar_t))
        self._live_open(coin, 1, o, stp, ts)
        self.note(f"{coin} Kalman BUY: daily close ${B['c'][i]:,.2f} above the upper band ${B['up'][i]:,.2f}; paper long at ${o:,.2f}, "
                  f"stop ${stp:,.2f} (low - 3 x ATR100)", push=True)

    def _minute(self, coin, C, ts, o, h, l):
        p = C["pos"]
        if not p:
            return
        if (p["side"] > 0 and l <= p["stop"]) or (p["side"] < 0 and h >= p["stop"]):
            px = min(o, p["stop"]) if p["side"] > 0 else max(o, p["stop"])
            pct = self._close(C, ts, px, "Trailing stop")
            self.note(f"{coin}: paper {'long' if p['side'] > 0 else 'short'} stopped at ${px:,.2f} ({pct * 100:+.2f}%) - flat until the next signal",
                      push=True)
            self._live_after_stop(coin)

    def _pass(self):
        now = int(time.time()); done_min = now // 60 * 60 - 60       # last completed minute
        if not self.st.get("start"):
            self.st["start"] = datetime.now(IST).strftime("%d %b %Y %H:%M IST")
            for coin in ct.PAIRS:
                self.st["coins"][coin] = dict(pos=None, trades=[], n=0, wins=0, equity=CAP, last_min=done_min, bk=done_min // BAR * BAR,
                                              ut_stop=None, ut_side=None, last_bar=None)
            self.note("Paper Kalman Breakout Bands started flat (daily, buy only, 3 x ATR100 trailing stop). The first trade is the next new signal.")
        for coin, C in self.st["coins"].items():
            if C.get("ut_stop") is None:                               # show the indicator's side straight away
                B = self._bars(coin, C["bk"] - BAR)
                if B["t"] and B["up"][-1] is not None:
                    C["ut_stop"] = round(B["up"][-1], 2); C["ut_side"] = "above" if B["c"][-1] > B["up"][-1] else "below"; C["last_bar"] = B["t"][-1]
            t0 = C["last_min"] + 60
            while t0 <= done_min:
                t1 = min(done_min, t0 + 86400 - 60)
                rows = [r for r in self.dcx.candles(ct.PAIRS[coin], "1", t0, t1 + 59) if t0 <= r[0] <= t1]
                for (ts, o, h, l, c) in rows:
                    ts, o, h, l, c = int(ts), float(o), float(h), float(l), float(c)
                    b = ts // BAR * BAR
                    while b > C["bk"]:                                 # new 4-hour bar(s) started: act on the bar(s) that closed
                        closed = C["bk"]; C["bk"] += BAR
                        if C["bk"] == b:
                            self._bar_close(coin, C, closed, ts, o)
                    self._minute(coin, C, ts, o, h, l)
                    C["last_min"] = ts; self.price[coin] = c
                if not rows:
                    C["last_min"] = max(C["last_min"], t1 if t1 < done_min - 600 else C["last_min"])
                t0 = t1 + 60
                if not rows:
                    break
            self._live_check(coin)

    def run_once(self):
        with self.lock:
            try:
                self._pass(); self.last_error = None
            except Exception as ex:  # noqa: BLE001
                self.last_error = f"{type(ex).__name__}: {str(ex)[:200]}"
            self.last_run = datetime.now(IST).strftime("%d %b %H:%M:%S")
            self._save()

    def status(self):
        out = {}
        for coin, C in (self.st.get("coins") or {}).items():
            p = C.get("pos"); px = self.price.get(coin)
            pos = None
            if p:
                pos = dict(p, side="BUY" if p["side"] > 0 else "SELL", open_pct=round(p["side"] * (px / p["entry"] - 1) * 100, 2) if px else None)
            nb = (C.get("bk") or 0) + BAR
            out[coin] = dict(price=px, pos=pos, trades=list(reversed(C.get("trades") or []))[:40], n=C.get("n", 0), wins=C.get("wins", 0),
                             equity=C.get("equity", CAP), ret_pct=round((C.get("equity", CAP) / CAP - 1) * 100, 2), ut_stop=C.get("ut_stop"),
                             ut_side=C.get("ut_side"), next_bar=_t(nb) if C.get("bk") else None)
        return dict(start=self.st.get("start"), rules="Kalman Breakout Bands, daily, buy only: close above the upper band, stop low - 3 x ATR(100) trailing",
                    capital=CAP, cost_pct=COST * 100, coins=out, notes=(self.st.get("notes") or [])[-30:], last_run=self.last_run,
                    last_error=self.last_error, **self.live_status())

    def loop(self):
        while True:
            self.run_once(); time.sleep(60)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self.loop, daemon=True); self.thread.start()
