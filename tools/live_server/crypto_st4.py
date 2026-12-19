"""Supertrend 4-hour + daily EMA50 book, BTC / ETH with CoinDCX futures prices (17 Dec 2026, Amritpal: "Implement btc eth supertrend
live and paper"; Edge Scout 17 Dec P3, claude/improvement-round-2026-12-17.md: Binance 2023+ BTC +26.6%/yr, fall -33%; ETH +33.5%/yr,
fall -38%; tools/research/st4h_ema50.py, st4h_safety.py).
Rules:
  bars      4-hour candles, UTC (00, 04, ... 20 UTC = 05:30, 09:30 ... IST), built from CoinDCX 1-hour candles (last 120 days)
  Supertrend  TradingView formula, ATR(10) (RMA), multiplier 4, on hl2
  filter    the last COMPLETED UTC day's close vs its EMA50 (CoinDCX daily candles); a 4-hour bar on day D uses day D-1
  wanted    LONG if Supertrend is up and the filter is up; SHORT if Supertrend is down and the filter is down; otherwise FLAT
  act       at each 4-hour close: an open trade whose side is no longer wanted closes at the next 4-hour open; a new trade opens at the
            next open only when the wanted state CHANGES to long / short (starts flat; after a safety stop, flat until the next change)
  safety stop  the Supertrend line -/+ SAFETY_K x ATR(10) of the closed bar, trailed each bar (only tighter), checked minute by minute;
            it is there so a live CoinDCX position always has an exchange stop (backtest: st4h_safety.py)
Paper always (Rs 1,00,000 per coin, compounded, 0.15% a round trip; funding not counted). LIVE per coin via crypto_live.py: OFF by
default, the app password + LIVE to turn on, one live bot per coin across all crypto bots (app.py)."""
import time

import crypto_tb as ct
from crypto_kb import IST, _t  # noqa: F401
from crypto_kb4 import CryptoKB4

MULT, ATRN, EMAN = 4.0, 10, 50
SAFETY_K = 1.0


def supertrend(h, l, c, m=MULT, n=ATRN):
    """-> (direction +1 / -1 / 0 while warming up, line, ATR) per bar."""
    N = len(c); atr = [0.0] * N; d = [0] * N; line = [None] * N
    if not N:
        return d, line, atr
    fu = [0.0] * N; fl = [0.0] * N; dd = 1
    for i in range(N):
        pc = c[i - 1] if i else c[0]
        tr = max(h[i] - l[i], abs(h[i] - pc), abs(l[i] - pc))
        atr[i] = tr if i == 0 else atr[i - 1] + (tr - atr[i - 1]) / n
        hl2 = (h[i] + l[i]) / 2; ub = hl2 + m * atr[i]; lb = hl2 - m * atr[i]
        if i == 0:
            fu[i], fl[i] = ub, lb
        else:
            fu[i] = ub if (ub < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
            fl[i] = lb if (lb > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
            if dd == -1 and c[i] > fu[i - 1]:
                dd = 1
            elif dd == 1 and c[i] < fl[i - 1]:
                dd = -1
        d[i] = dd if i >= n else 0
        line[i] = fl[i] if dd == 1 else fu[i]
    return d, line, atr


def ema(xs, n=EMAN):
    out = []; a = 2 / (n + 1)
    for i, x in enumerate(xs):
        out.append(x if i == 0 else out[-1] + a * (x - out[-1]))
    return out


class CryptoST4(CryptoKB4):
    LIVE_NAME = "Supertrend 4-hour"
    DIRNAME = "crypto_st4"
    # 19 Dec 2026 (Amritpal: "put SOL"): SOL added as a PAPER book - the only extra coin that passed Edge Scout's 17 Dec check
    # (st4h_ema50.py: SOL 2023+ +69.1%/yr, return/DD 1.18 vs hold 0.68; BNB weak, XRP failed). No live switch for SOL (app.py allows BTC / ETH).
    PAIR = {**ct.PAIRS, "SOL": "B-SOL_USDT"}
    SIDES = {"BTC": 2, "ETH": 2, "SOL": 2}
    GATE = {}

    def _daily(self, coin, now):
        rows = []
        for k in range(2, 0, -1):
            rows += self.dcx.candles(self.PAIR[coin], "1D", now - k * 400 * 86400, now - (k - 1) * 400 * 86400)
        g = {}
        for (ts, o, h, l, c) in sorted(set(rows)):
            b = int(ts) // 86400 * 86400
            if b + 86400 <= now:
                g[b] = float(c)
        return g

    def _bars(self, coin, need_to):
        B = self.bars.get(coin)
        if B and B["t"] and B["t"][-1] >= need_to:
            return B
        now = int(time.time())
        g = self._candles(coin, now)
        ts = sorted(g)
        B = dict(t=ts, o=[g[b][0] for b in ts], h=[g[b][1] for b in ts], l=[g[b][2] for b in ts], c=[g[b][3] for b in ts])
        B["d"], B["line"], B["atr"] = supertrend(B["h"], B["l"], B["c"])
        D = self._daily(coin, now); days = sorted(D); E = ema([D[x] for x in days])
        dclose = dict(zip(days, (D[x] for x in days))); dema = dict(zip(days, E))
        B["f"], B["fc"], B["fe"], B["want"] = [], [], [], []
        for i, b in enumerate(ts):
            y = b // 86400 * 86400 - 86400                       # the last completed UTC day
            fc, fe = dclose.get(y), dema.get(y)
            f = 0 if fc is None or fe is None else (1 if fc > fe else -1)
            B["f"].append(f); B["fc"].append(fc); B["fe"].append(fe)
            B["want"].append(B["d"][i] if B["d"][i] != 0 and B["d"][i] == f else 0)
        B["up"] = B["lo"] = B["line"]; B["sig"] = [0] * len(ts)   # (fields the Kalman base reads on start-up)
        self.bars[coin] = B
        return B

    def _bar_close(self, coin, C, bar_t, ts, o):
        B = self._bars(coin, bar_t)
        if bar_t not in B["t"]:
            if time.time() - (bar_t + self.BAR) < 600:               # 19 Dec 2026 (audit): CoinDCX publishes late - try again next pass
                self.bars.pop(coin, None); raise RuntimeError(f"{coin}: candle {_t(bar_t)} not published by CoinDCX yet - retrying")
            self.note(f"{coin}: 4-hour candle {_t(bar_t)} missing from CoinDCX - no action"); return
        i = B["t"].index(bar_t)
        w, w0 = B["want"][i], (B["want"][i - 1] if i else 0)
        C.update(st_dir=B["d"][i], st_line=round(B["line"][i], 2) if B["line"][i] is not None else None, atr=round(B["atr"][i], 2),
                 filt=B["f"][i], dclose=B["fc"][i], dema=round(B["fe"][i], 2) if B["fe"][i] is not None else None, want=w, last_bar=bar_t)
        p = C["pos"]
        if p and w != p["side"]:
            pct = self._close(C, ts, o, "Supertrend flip" if B["d"][i] != p["side"] else "Daily EMA50 filter turned")
            self._live_close(coin, "rule exit at the 4-hour open")
            self.note(f"{coin} Supertrend 4-hour: {'long' if p['side'] > 0 else 'short'} closed at ${o:,.2f} ({pct * 100:+.2f}%) - "
                      f"Supertrend {'up' if B['d'][i] > 0 else 'down'}, daily close {'above' if B['f'][i] > 0 else 'below'} EMA50", push=True)
            p = None
        if p:                                                     # trail the safety stop (only tighter)
            ns = B["line"][i] - p["side"] * SAFETY_K * B["atr"][i]
            if (p["side"] > 0 and ns > p["stop"]) or (p["side"] < 0 and ns < p["stop"]):
                p["stop"] = round(ns, 2); self._live_stop(coin, p["stop"])
            return
        if not w or w == w0:
            return
        stp = B["line"][i] - w * SAFETY_K * B["atr"][i]
        if (w > 0 and o <= stp) or (w < 0 and o >= stp):
            self.note(f"{coin} Supertrend 4-hour {'BUY' if w > 0 else 'SELL'}: opened ${o:,.2f}, already beyond the safety stop ${stp:,.2f} - skipped")
            return
        C["pos"] = dict(side=w, entry=round(o, 2), entry_t=_t(ts), stop=round(stp, 2), stop0=round(stp, 2), signal_bar=_t(bar_t), ets=int(ts))
        self._live_open(coin, w, o, stp, ts)
        self.note(f"{coin} Supertrend 4-hour {'BUY' if w > 0 else 'SELL'}: Supertrend {'up' if w > 0 else 'down'} (line ${B['line'][i]:,.2f}) and the daily "
                  f"close ${B['fc'][i]:,.2f} {'above' if w > 0 else 'below'} EMA50 ${B['fe'][i]:,.2f}; paper {'long' if w > 0 else 'short'} at ${o:,.2f}, "
                  f"safety stop ${stp:,.2f}", push=True)

    def _minute(self, coin, C, ts, o, h, l):
        p = C["pos"]
        if p and ((p["side"] > 0 and l <= p["stop"]) or (p["side"] < 0 and h >= p["stop"])):
            px = min(o, p["stop"]) if p["side"] > 0 else max(o, p["stop"])
            pct = self._close(C, ts, px, "Safety stop")
            self.note(f"{coin}: paper {'long' if p['side'] > 0 else 'short'} hit the safety stop at ${px:,.2f} ({pct * 100:+.2f}%) - flat until the "
                      "wanted side changes again", push=True)
            self._live_after_stop(coin)

    def _pass(self):
        super()._pass()
        for coin, C in self.st["coins"].items():                 # show the indicator state straight away
            if C.get("want") is None:
                B = self._bars(coin, C["bk"] - self.BAR)
                if B["t"]:
                    i = len(B["t"]) - 1
                    C.update(st_dir=B["d"][i], st_line=round(B["line"][i], 2), atr=round(B["atr"][i], 2), filt=B["f"][i], dclose=B["fc"][i],
                             dema=round(B["fe"][i], 2) if B["fe"][i] is not None else None, want=B["want"][i], last_bar=B["t"][i])

    def status(self):
        s = super().status()
        for coin, C in (self.st.get("coins") or {}).items():
            if coin in s["coins"]:
                s["coins"][coin].update(st_dir=C.get("st_dir"), st_line=C.get("st_line"), atr=C.get("atr"), filt=C.get("filt"),
                                        dclose=C.get("dclose"), dema=C.get("dema"), want=C.get("want"))
        s["rules"] = (f"Supertrend({ATRN}, {MULT:g}) on 4-hour candles + daily EMA{EMAN} filter, BTC and ETH (SOL paper only), both sides: long while Supertrend is up and "
                      f"yesterday's close is above its EMA{EMAN}, short while it is down and below, flat otherwise; changes at the next 4-hour open; "
                      f"safety stop at the Supertrend line {'-/+ ' + format(SAFETY_K, 'g') + ' x ATR' if SAFETY_K else ''}")
        s["safety_k"] = SAFETY_K
        return s

    def note(self, txt, push=False):
        if txt.startswith("SOL added"):
            txt = "SOL added to the Supertrend 4-hour book (paper only), starting flat; the first trade is the next change of the wanted side."
        if txt.startswith("Paper Kalman Breakout Bands started flat"):
            txt = "Paper Supertrend 4-hour + daily EMA50 started flat (BTC and ETH, both sides). The first trade is the next change of the wanted side."
        super().note(txt, push)
