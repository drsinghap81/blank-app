"""5 Dec 2026: does CoinDCX's public futures candle API give 5-minute ETH candles, how many per call, and how far back (for crypto_sq.py)."""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "live_server"))
import crypto_tb as ct
d = ct.DCX(); now = int(time.time())
for res, span in (("5", 3 * 86400), ("5", 86400), ("1", 6 * 3600), ("15", 3 * 86400)):
    try:
        r = d.candles("B-ETH_USDT", res, now - span, now)
        print(f"R| res {res} span {span / 3600:.0f}h: {len(r)} candles, first {time.strftime('%d %b %H:%M', time.gmtime(r[0][0])) if r else '-'} "
              f"last {time.strftime('%d %b %H:%M:%S', time.gmtime(r[-1][0])) if r else '-'} UTC (now {time.strftime('%H:%M:%S', time.gmtime(now))}), last row {r[-1] if r else None}", flush=True)
    except Exception as ex:  # noqa: BLE001
        print(f"R| res {res}: error {ex}", flush=True)
print(f"R| USDTINR {d.usdtinr()}", flush=True)
