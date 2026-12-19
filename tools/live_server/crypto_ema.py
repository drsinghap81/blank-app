"""10/20 EMA cross, DAILY, BUY ONLY, BTC / ETH with CoinDCX futures prices (19 Dec 2026, Amritpal: TradingView "EMA Cross 10 20" ->
"Backtest now" -> "fine tune" / "logical SL" -> "Ok make it live and paper both"; private test claude/ema-10-20-cross-crypto-test.md:
Yahoo 2023 -> Dec 2026 long only BTC +42%/yr, fall -27%; ETH +25%/yr, fall -51%; tuning and filters did not carry forward; a stop
changed almost nothing (3 x ATR14 from entry: BTC +41%, ETH +26%).
Rules:
  bars      daily, UTC days (close 05:30 IST), CoinDCX daily candles
  wanted    LONG while the 10-day EMA of the close is above the 20-day EMA, otherwise FLAT (no short side)
  act       at each daily close: a long whose 10 EMA has dropped below the 20 EMA closes at the next day's open; a new long opens at the
            next open only on a fresh cross up (10 EMA was not above the 20 EMA the day before). Starts flat; after a stop, flat until
            the next fresh cross up.
  safety stop  entry price - 3 x ATR(14) of the signal day, fixed (not trailed), checked minute by minute; it is there so a live
            CoinDCX position always has an exchange stop.
Paper always (Rs 1,00,000 per coin, compounded, 0.15% a round trip; funding not counted). LIVE per coin via crypto_live.py: OFF by
default, the app password + LIVE to turn on, one live bot per coin across all crypto bots (app.py)."""
import time

import crypto_tb as ct
from crypto_kb import CryptoKB, _t

FAST, SLOW, ATRN, ATRK = 10, 20, 14, 3.0


def ema(xs, n):
    out = []; a = 2 / (n + 1)
    for i, x in enumerate(xs):
        out.append(x if i == 0 else out[-1] + a * (x - out[-1]))
    return out


def atr(h, l, c, n=ATRN):
    out = []
    for i in range(len(c)):
        pc = c[i - 1] if i else c[0]
        tr = max(h[i] - l[i], abs(h[i] - pc), abs(l[i] - pc))
        out.append(tr if i == 0 else out[-1] + (tr - out[-1]) / n)
    return out


class CryptoEMA(CryptoKB):
    LIVE_NAME = "EMA 10/20 daily"
    DIRNAME = "crypto_ema"
    TF = "daily"
    # 19 Dec 2026 (Amritpal: "Yes add paper and live"): SOL added, paper and live (research/ema_assets.py: SOL 2023+ long only +68%/yr,
    # fall -54% vs holding +55% / -79%; last 12 m +17% vs -53%). CoinDCX B-SOL_USDT: quantity step 0.01, price step 0.01, max 5x.
    PAIR = {**ct.PAIRS, "SOL": "B-SOL_USDT"}
    SIDES = {"BTC": 1, "ETH": 1, "SOL": 1}
    GATE = {}

    def _bars(self, coin, need_to):
        B = self.bars.get(coin)
        if B and B["t"] and B["t"][-1] >= need_to:
            return B
        B = super()._bars(coin, need_to)
        B["ef"] = ema(B["c"], FAST); B["es"] = ema(B["c"], SLOW); B["atr14"] = atr(B["h"], B["l"], B["c"])
        B["want"] = [1 if i >= SLOW and B["ef"][i] > B["es"][i] else 0 for i in range(len(B["t"]))]
        return B

    def _state(self, C, B, i):
        C.update(ema_f=round(B["ef"][i], 2), ema_s=round(B["es"][i], 2), want=B["want"][i], dclose=B["c"][i],
                 gap_pct=round((B["ef"][i] / B["es"][i] - 1) * 100, 2), last_bar=B["t"][i], ut_stop=None)

    def _bar_close(self, coin, C, bar_t, ts, o):
        B = self._bars(coin, bar_t)
        if bar_t not in B["t"]:
            if time.time() - (bar_t + self.BAR) < 600:               # 19 Dec 2026 (audit): CoinDCX publishes late - try again next pass
                self.bars.pop(coin, None); raise RuntimeError(f"{coin}: candle {_t(bar_t)} not published by CoinDCX yet - retrying")
            self.note(f"{coin}: daily candle {_t(bar_t)} missing from CoinDCX - no action"); return
        i = B["t"].index(bar_t)
        w, w0 = B["want"][i], (B["want"][i - 1] if i else 0)
        self._state(C, B, i)
        p = C["pos"]
        if p and not w:
            pct = self._close(C, ts, o, "10 EMA crossed below 20 EMA")
            self._live_close(coin, "EMA cross down - exit at the daily open")
            self.note(f"{coin} EMA 10/20: 10 EMA ${B['ef'][i]:,.2f} fell below 20 EMA ${B['es'][i]:,.2f}; long closed at ${o:,.2f} ({pct * 100:+.2f}%)", push=True)
            return
        if p or not w or w0:
            return
        stp = o - ATRK * B["atr14"][i]
        C["pos"] = dict(side=1, entry=round(o, 2), entry_t=_t(ts), stop=round(stp, 2), stop0=round(stp, 2), signal_bar=_t(bar_t), ets=int(ts))
        self._live_open(coin, 1, o, stp, ts)
        self.note(f"{coin} EMA 10/20 BUY: 10 EMA ${B['ef'][i]:,.2f} crossed above 20 EMA ${B['es'][i]:,.2f} (close ${B['c'][i]:,.2f}); paper long at "
                  f"${o:,.2f}, safety stop ${stp:,.2f} (3 x ATR14)", push=True)

    def _minute(self, coin, C, ts, o, h, l):
        p = C["pos"]
        if p and l <= p["stop"]:
            px = min(o, p["stop"])
            pct = self._close(C, ts, px, "Safety stop")
            self.note(f"{coin}: paper long hit the safety stop at ${px:,.2f} ({pct * 100:+.2f}%) - flat until the next fresh cross up", push=True)
            self._live_after_stop(coin)

    def _pass(self):
        super()._pass()
        for coin, C in self.st["coins"].items():                  # show the indicator state straight away
            if C.get("want") is None:
                B = self._bars(coin, C["bk"] - self.BAR)
                if B["t"]:
                    self._state(C, B, len(B["t"]) - 1)

    def status(self):
        s = super().status()
        for coin, C in (self.st.get("coins") or {}).items():
            if coin in s["coins"]:
                s["coins"][coin].update(ema_f=C.get("ema_f"), ema_s=C.get("ema_s"), want=C.get("want"), dclose=C.get("dclose"), gap_pct=C.get("gap_pct"))
        s["rules"] = (f"{FAST}/{SLOW} EMA cross on daily closes, BTC, ETH and SOL, buy only: long when the {FAST}-day EMA crosses above the {SLOW}-day EMA, "
                      f"out when it crosses back below; trades at the next daily open (05:30 IST); safety stop {ATRK:g} x ATR({ATRN}) under the entry")
        return s

    def note(self, txt, push=False):
        if txt.startswith("Paper Kalman Breakout Bands started flat"):
            txt = "Paper EMA 10/20 daily cross started flat (BTC, ETH and SOL, buy only). The first trade is the next fresh cross up."
        if txt.startswith("SOL added"):
            txt = "SOL added to the EMA 10/20 daily book (paper, live switch available), starting flat; the first trade is the next fresh cross up."
        super().note(txt, push)
