"""CoinDCX daily futures candles for BTC / ETH since 2022 (29 Nov 2026, for the "Crypto Top Bottom Map" chart). Prints R|J chunks."""
import json
import time

import requests

out = {}
for coin, pair in (("BTC", "B-BTC_USDT"), ("ETH", "B-ETH_USDT")):
    now = int(time.time()); rows = []
    for k in range(3):
        try:
            r = requests.get("https://public.coindcx.com/market_data/candlesticks", params={"pair": pair, "from": now - 1900 * 86400, "to": now,
                             "resolution": "1D", "pcode": "f"}, timeout=30).json()
            rows = r.get("data") or []; break
        except Exception:  # noqa: BLE001
            time.sleep(3)
    rows = sorted({int(x["time"] / (1000 if x["time"] > 1e11 else 1)): (x["open"], x["high"], x["low"], x["close"]) for x in rows}.items())
    out[coin] = [[t, *v] for t, v in rows]
    print(f"R| {coin}: {len(rows)} days from {time.strftime('%Y-%m-%d', time.gmtime(rows[0][0]))} to {time.strftime('%Y-%m-%d', time.gmtime(rows[-1][0]))}", flush=True)
s = json.dumps(out, separators=(",", ":"))
for k in range(0, len(s), 20000):
    print("R|J " + s[k:k + 20000], flush=True)
print("R|END", flush=True)
