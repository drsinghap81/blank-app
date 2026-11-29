"""Print UT Bot (2, 1) daily signals on CoinDCX ETH / BTC for the last 120 days - check against Amritpal's TradingView chart (29 Nov 2026)."""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ut_bot_crypto as u
for coin, pair in u.ct.PAIRS.items():
    d = u.fetch(pair, "1D", u.NOW - 900 * 86400, 400)
    s = u.ut(d, 2, 1)
    for i in range(len(d) - 120, len(d)):
        if s[i]:
            print(f"R| {coin} {d.index[i]:%Y-%m-%d} {'BUY ' if s[i] > 0 else 'SELL'} close {d.Close.iloc[i]:.2f}", flush=True)
