"""UT Bot paper book on BTC / ETH with CoinDCX futures prices (29 Nov 2026, Amritpal: "yes add and start trade as cryptos trade
continuously" - the version that held up in claude/ut-bot-crypto-test.md).

Rules (tools/research/ut_bot_sl.py, the tested version):
  bars      4-hour candles, UTC (00, 04, 08, 12, 16, 20 UTC), built from CoinDCX 1-hour candles
  indicator UT Bot (HPotter's ATR trailing stop, the Pine v4 code), key 4.5, ATR period 7 (Pine RMA of true range)
  signal    Buy = the 4-hour close crosses above the trailing stop, Sell = below; known when the bar closes
  entry     at the next 4-hour bar's open (its first minute's open); both sides: a Sell closes a long and goes short, and vice versa
  stop      the SIGNAL candle's low (long) / high (short), live from entry, checked minute by minute: filled at the stop, or at the
            minute's open if it gapped through. If the entry opens already beyond the stop, the trade is skipped.
            After a stop: flat until the next signal. A signal in the direction already held changes nothing.
Paper only: notional Rs 1,00,000 per coin, compounded, 0.15% cost a round trip (CoinDCX taker fee 0.059% a side + slippage).
Starts flat and takes the first NEW signal. No orders, no keys."""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import crypto_tb as ct
from crypto_live import LiveMirror

KEY, PER = 4.5, 7
BAR = 4 * 3600
COST = 0.0015
CAP = 100000.0
TRADES_KEEP = 300
IST = timezone(timedelta(hours=5, minutes=30))


def ut(h, l, c, key=KEY, per=PER):
    """UT Bot on lists of highs / lows / closes -> (signals, trailing stops); 1 buy, -1 sell, 0 none."""
    n = len(c); atr = [0.0] * n; stop = [0.0] * n; sig = [0] * n
    for i in range(n):
        pc = c[i - 1] if i else c[0]
        tr = max(h[i] - l[i], abs(h[i] - pc), abs(l[i] - pc)) if i else h[i] - l[i]
        atr[i] = tr if i == 0 else (atr[i - 1] * (per - 1) + tr) / per
        nl = key * atr[i]; p = stop[i - 1] if i else 0.0; c1 = c[i - 1] if i else 0.0
        if c[i] > p and c1 > p:
            stop[i] = max(p, c[i] - nl)
        elif c[i] < p and c1 < p:
            stop[i] = min(p, c[i] + nl)
        else:
            stop[i] = c[i] - nl if c[i] > p else c[i] + nl
        if i and c1 <= stop[i - 1] and c[i] > stop[i]:
            sig[i] = 1
        elif i and c1 >= stop[i - 1] and c[i] < stop[i]:
            sig[i] = -1
    return sig, stop


def _t(ts):
    return datetime.fromtimestamp(ts, IST).strftime("%d %b %H:%M")


class CryptoUT(LiveMirror):
    LIVE_NAME = "UT Bot"

    def __init__(self, data_dir, log=lambda ev, **kw: None, alert=None, dcx=None):
        self.dir = os.path.join(data_dir, "crypto_ut"); os.makedirs(self.dir, exist_ok=True)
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
        """completed 4-hour bars up to and including the bar starting at need_to (from 1-hour candles, last 40 days)."""
        B = self.bars.get(coin)
        if B and B["t"] and B["t"][-1] >= need_to:
            return B
        now = int(time.time()); rows = []
        for k in (2, 1):
            rows += self.dcx.candles(ct.PAIRS[coin], "60", now - k * 20 * 86400, now - (k - 1) * 20 * 86400)
        g = {}
        for (ts, o, h, l, c) in sorted(set(rows)):
            ts, o, h, l, c = int(ts), float(o), float(h), float(l), float(c)
            b = ts // BAR * BAR
            if b + BAR > now:
                continue                                     # bar not finished
            x = g.get(b)
            g[b] = [o, h, l, c, 1] if x is None else [x[0], max(x[1], h), min(x[2], l), c, x[4] + 1]
        ts = sorted(b for b in g if g[b][4] == 4)            # all four hours present
        B = dict(t=ts, o=[g[b][0] for b in ts], h=[g[b][1] for b in ts], l=[g[b][2] for b in ts], c=[g[b][3] for b in ts])
        B["sig"], B["stop"] = ut(B["h"], B["l"], B["c"])
        self.bars[coin] = B
        return B

    # ---------------------------------------------------------------- book
    def _close(self, C, ts, px, why):
        p = C["pos"]; pct = p["side"] * (px / p["entry"] - 1) - COST
        C["equity"] = round(C["equity"] * (1 + pct), 2)
        C["trades"] = (C["trades"] + [dict(side="BUY" if p["side"] > 0 else "SELL", entry=p["entry"], entry_t=p["entry_t"], ets=p.get("ets"), xts=int(ts), stop0=p.get("stop0"), stop=p.get("stop"), exit=round(px, 2),
                                           exit_t=_t(ts), why=why, pct=round(pct * 100, 2))])[-TRADES_KEEP:]
        C["n"] += 1; C["wins"] += pct > 0; C["pos"] = None
        return pct

    def _bar_close(self, coin, C, bar_t, ts, o):
        """the 4-hour bar starting at bar_t has closed; act on its signal at the next bar's open o (minute ts)."""
        B = self._bars(coin, bar_t)
        if bar_t not in B["t"]:
            if time.time() - (bar_t + BAR) < 600:               # 19 Dec 2026 (audit): CoinDCX publishes late - try again next pass
                self.bars.pop(coin, None); raise RuntimeError(f"{coin}: candle {_t(bar_t)} not published by CoinDCX yet - retrying")
            self.note(f"{coin}: 4-hour bar {_t(bar_t)} missing from CoinDCX candles - no action"); return
        i = B["t"].index(bar_t); s = B["sig"][i]
        C["ut_stop"] = round(B["stop"][i], 2); C["ut_side"] = "buy" if B["c"][i] > B["stop"][i] else "sell"; C["last_bar"] = bar_t
        if not s:
            return
        p = C["pos"]
        if p and p["side"] == s:
            return
        word = "BUY" if s > 0 else "SELL"
        if p:
            pct = self._close(C, ts, o, "Opposite signal")
            self._live_close(coin, "opposite signal")
            self.note(f"{coin} UT {word} signal: closed the {'long' if p['side'] > 0 else 'short'} at ${o:,.2f} ({pct * 100:+.2f}%)")
        stp = B["l"][i] if s > 0 else B["h"][i]
        if (s > 0 and o <= stp) or (s < 0 and o >= stp):
            self.note(f"{coin} UT {word}: opened ${o:,.2f}, already beyond the signal candle's {'low' if s > 0 else 'high'} ${stp:,.2f} - skipped"); return
        C["pos"] = dict(side=s, entry=round(o, 2), entry_t=_t(ts), stop=round(stp, 2), stop0=round(stp, 2), signal_bar=_t(bar_t), ets=int(ts))
        self._live_open(coin, s, o, stp, ts)
        self.note(f"{coin} UT {word}: paper {'long' if s > 0 else 'short'} at ${o:,.2f}, stop ${stp:,.2f} (signal candle {'low' if s > 0 else 'high'})",
                  push=True)

    def _minute(self, coin, C, ts, o, h, l):
        p = C["pos"]
        if not p:
            return
        if (p["side"] > 0 and l <= p["stop"]) or (p["side"] < 0 and h >= p["stop"]):
            px = min(o, p["stop"]) if p["side"] > 0 else max(o, p["stop"])
            pct = self._close(C, ts, px, "Candle stop")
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
            self.note(f"Paper UT Bot started flat (4-hour, key {KEY}, ATR {PER}, candle stop). The first trade is the next new signal.")
        for coin, C in self.st["coins"].items():
            if C.get("ut_stop") is None:                               # show the indicator's side straight away
                B = self._bars(coin, C["bk"] - BAR)
                if B["t"]:
                    C["ut_stop"] = round(B["stop"][-1], 2); C["ut_side"] = "buy" if B["c"][-1] > B["stop"][-1] else "sell"; C["last_bar"] = B["t"][-1]
            t0 = C["last_min"] + 60
            while t0 <= done_min:
                t1 = min(done_min, t0 + 86400 - 60)
                rows = [r for r in self.dcx.candles(ct.PAIRS[coin], "1", t0, t1 + 59) if t0 <= r[0] <= t1]
                for (ts, o, h, l, c) in rows:
                    ts, o, h, l, c = int(ts), float(o), float(h), float(l), float(c)
                    b = ts // BAR * BAR
                    while b > C["bk"]:                                 # new bar(s) started: act on the bar that closed
                        closed = C["bk"]; nxt = closed + BAR
                        if nxt == b:                                   # 19 Dec 2026 (audit): marked done only AFTER it was handled,
                            self._bar_close(coin, C, closed, ts, o)     # so a CoinDCX error is retried next pass, not lost
                        C["bk"] = nxt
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
        return dict(start=self.st.get("start"), rules=f"UT Bot 4-hour, key {KEY}, ATR {PER}, both sides, stop at the signal candle",
                    capital=CAP, cost_pct=COST * 100, coins=out, notes=(self.st.get("notes") or [])[-30:], last_run=self.last_run,
                    last_error=self.last_error, **self.live_status())

    def loop(self):
        while True:
            self.run_once(); time.sleep(30)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self.loop, daemon=True); self.thread.start()
