"""probe: can Deribit's history API give 5-minute candles for EXPIRED BTC / ETH options? (4 Dec 2026)"""
import json, urllib.request, urllib.parse, time
from datetime import datetime, timedelta, timezone
for host in ("https://history.deribit.com", "https://www.deribit.com"):
    for inst in ("BTC-28NOV26-90000-C", "BTC-27NOV26-90000-C", "BTC-26DEC26-100000-C", "ETH-28NOV26-3000-C"):
        t1 = int(datetime(2026, 11, 26, tzinfo=timezone.utc).timestamp() * 1000); t0 = t1 - 2 * 86400000
        q = urllib.parse.urlencode(dict(instrument_name=inst, start_timestamp=t0, end_timestamp=t1, resolution=5))
        try:
            r = json.load(urllib.request.urlopen(f"{host}/api/v2/public/get_tradingview_chart_data?{q}", timeout=30))["result"]
            print(f"R| {host} {inst}: status {r.get('status')} bars {len(r.get('ticks') or [])} nonzero-vol {sum(1 for v in (r.get('volume') or []) if v)}", flush=True)
        except Exception as e:
            print(f"R| {host} {inst}: {str(e)[:100]}", flush=True)
        time.sleep(0.3)
# how many trades a day on BTC options, total and near ATM daily
q = urllib.parse.urlencode(dict(currency="BTC", kind="option", start_timestamp=int(datetime(2026,11,25,13,tzinfo=timezone.utc).timestamp()*1000), end_timestamp=int(datetime(2026,11,25,14,tzinfo=timezone.utc).timestamp()*1000), count=1000))
r = json.load(urllib.request.urlopen("https://history.deribit.com/api/v2/public/get_last_trades_by_currency_and_time?" + q, timeout=30))["result"]
from collections import Counter
c = Counter(t["instrument_name"] for t in r["trades"]); print("R| BTC option trades 13-14 UTC 25 Nov:", len(r["trades"]), "has_more", r.get("has_more"), "top:", c.most_common(8), flush=True)
