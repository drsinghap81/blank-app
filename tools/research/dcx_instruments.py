"""5 Dec 2026 (Amritpal: "Does this work on US futures that are listed on coindcx"): list CoinDCX USDT futures that are not crypto
(US stocks / indices / commodities), and how much 5-minute history CoinDCX has for each."""
import json, time, urllib.request
def get(u):
    return json.loads(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read())
ins = get("https://api.coindcx.com/exchange/v1/derivatives/futures/data/active_instruments?margin_currency_short_name[]=USDT")
print("R| active USDT futures", len(ins))
print("R| all:", " ".join(sorted(x.replace("B-", "").replace("_USDT", "") for x in ins)))
