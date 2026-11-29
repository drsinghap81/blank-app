"""UT Bot (2, 1) daily trades on CoinDCX ETH / BTC (always in, fill at the next open, 0.15% a round trip) - every trade, for checking
against Amritpal's TradingView chart (29 Nov 2026)."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ut_bot_crypto as u  # noqa: E402
for coin, pair in u.ct.PAIRS.items():
    d = u.fetch(pair, "1D", u.NOW - 2000 * 86400, 400)
    s = u.ut(d, 2, 1); tr, op = u.trade(d, s, True)
    sig = {d.index[i]: s[i] for i in range(len(d)) if s[i]}
    eq = 1.0
    for ed, xd, r in tr:
        eq *= 1 + r
        print(f"R| {coin} in {ed:%Y-%m-%d} out {xd:%Y-%m-%d} {r * 100:+6.1f}%  book {eq:.3f}", flush=True)
