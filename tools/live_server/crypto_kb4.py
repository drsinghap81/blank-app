"""Kalman Breakout Bands paper book on 4-HOUR bars, BTC / ETH with CoinDCX futures prices (29 Nov 2026, Amritpal: "Have you tested on 1H
hours or 4H" -> "Yes" to a 4-hour book; tools/research/kalman_bands_tf.py, CoinDCX 2022-26: BTC 4-hour buy only +20.4%/yr, fall -18.5%;
ETH 4-hour buy only +24.4%/yr, buy and sell +21.5%/yr and +66% in 2025-26).
Same rules as crypto_kb.py (the AIBitcoinTrend script as written, lookbacks in 4-hour BARS): 4-hour candles, UTC (00, 04, ... 20 UTC),
built from CoinDCX 1-hour candles (last 120 days). BTC buy only; ETH buy and sell (an opposite signal closes and reverses; a short's
stop is the signal bar's high + 3 x ATR(100), trailing down). Entry at the next 4-hour open; stop checked minute by minute, 24/7.
Paper always; LIVE per coin via crypto_live.py (one live bot per coin).
30 Nov 2026: BTC switched to buy AND sell with the trend rule (tools/research/kalman_trend_all.py, CoinDCX 4-hour 2022-26: +24.7%/yr,
fall -28%, last 12 m +37% vs buy only +20.4% / -26% / -2.8%): a BUY counts only when the close is above a rising 200-bar SMA (vs 20 bars
ago), a SELL only below a falling one; an ignored signal changes nothing. ETH unchanged (buy and sell, no trend rule)."""
import time

import crypto_tb as ct
from crypto_kb import CryptoKB


class CryptoKB4(CryptoKB):
    LIVE_NAME = "Kalman 4-hour"
    BAR = 4 * 3600
    DIRNAME = "crypto_kb4"
    TF = "4-hour"
    SIDES = {"BTC": 2, "ETH": 2}
    GATE = {"BTC": "SLOPE"}          # 30 Nov 2026, Amritpal "add BTC and put it live and paper both" (claude/trend-gate-band-walk-and-kalman-test.md)

    def _candles(self, coin, now):
        rows = []
        for k in range(6, 0, -1):
            rows += self.dcx.candles(self.PAIR[coin], "60", now - k * 20 * 86400, now - (k - 1) * 20 * 86400)
            time.sleep(0.2)
        g = {}
        for (ts, o, h, l, c) in sorted(set(rows)):
            ts, o, h, l, c = int(ts), float(o), float(h), float(l), float(c)
            b = ts // self.BAR * self.BAR
            if b + self.BAR > now:
                continue
            x = g.get(b)
            g[b] = [o, h, l, c, 1] if x is None else [x[0], max(x[1], h), min(x[2], l), c, x[4] + 1]
        return {b: tuple(v[:4]) for b, v in g.items() if v[4] == 4}
