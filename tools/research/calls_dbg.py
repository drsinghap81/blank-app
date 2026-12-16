"""17 Dec 2026: debug the call extractor on a few live articles (prints body text slices; keeps nothing)."""
import re
import sys
sys.path.insert(0, "tools")
import calls_daily as C  # noqa: E402

L = ["https://economictimes.indiatimes.com/markets/stocks/news/market-trading-guide-lupin-allied-blenders-among-5-stocks-to-buy-on-thursday-for-strong-returns/slideshow/136797122.cms",
     "https://www.livemint.com/market/stock-market-news/stocks-to-buy-tomorrow-lupin-hal-groww-bajaj-auto-check-price-targets-11797428731089.html",
     "https://www.moneycontrol.com/news/business/markets/"]
arts = C.feed_items()
for a in arts:
    if "moneycontrol" in a["link"] and a["at"].year == 2026:
        L.append(a["link"]); break
for u in L:
    h = C.get(u)
    n = len(re.findall(r'"articleBody"', h))
    t = C.body_text(h)
    print(f"R| ==== {u[:110]} | articleBody x{n} | {len(t)} chars", flush=True)
    for i in range(0, min(len(t), 3600), 300):
        print("R| " + t[i:i + 300], flush=True)
