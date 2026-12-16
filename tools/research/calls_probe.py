"""17 Dec 2026 probe: which outlet feeds list "stocks to buy" articles, and can GitHub Actions open the article pages
(the analyst, stock, target and stop sit in the article text, not the headline). Prints R| lines only; keeps nothing."""
import re
import sys

import requests

sys.path.insert(0, "tools/research")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
      "Accept-Language": "en-IN,en;q=0.9"}
FEEDS = {
    "MC market reports": "https://www.moneycontrol.com/rss/marketreports.xml",
    "MC buzzing": "https://www.moneycontrol.com/rss/buzzingstocks.xml",
    "MC latest": "https://www.moneycontrol.com/rss/latestnews.xml",
    "ET markets": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    "ET stocks": "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms",
    "ET recos": "https://economictimes.indiatimes.com/markets/stocks/recos/rssfeeds/46719339.cms",
    "Mint markets": "https://www.livemint.com/rss/markets",
    "BS markets": "https://www.business-standard.com/rss/markets-106.rss",
    "BT markets": "https://www.businesstoday.in/rssfeeds/?id=225346",
    "FE market": "https://www.financialexpress.com/market/feed/",
    "CNBC market": "https://www.cnbctv18.com/commonfeeds/v1/cne/rss/market.xml",
    "NDTV Profit": "https://feeds.feedburner.com/ndtvprofit-latest",
    "Zee Biz": "https://www.zeebiz.com/markets.xml",
    "HT markets": "https://www.hindustantimes.com/feeds/rss/business/rssfeed.xml",
}
PICK = re.compile(r"stocks? to (buy|sell)|buy or sell|stock picks|recommend|target price|top picks|stocks? to watch|trading ideas|technical picks|"
                  r"upgrade|downgrade|initiates? coverage|buy rating|sell rating|bets? on|picks?\b", re.I)


def get(u):
    try:
        r = requests.get(u, headers=UA, timeout=25)
        return r.status_code, r.text
    except Exception as e:  # noqa: BLE001
        return -1, str(e)[:80]


def text_of(h):
    h = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", h)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h))


for name, u in FEEDS.items():
    st, body = get(u)
    items = re.findall(r"(?is)<item>(.*?)</item>", body) if st == 200 else []
    picks = []
    for it in items:
        t = re.search(r"(?is)<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", it)
        l = re.search(r"(?is)<link>(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?</link>", it)
        if t and l and PICK.search(t.group(1)):
            picks.append((t.group(1).strip(), l.group(1).strip()))
    print(f"R| FEED {name}: http {st}, {len(items)} items, {len(picks)} pick-like", flush=True)
    for ttl, link in picks[:2]:
        s2, h = get(link)
        tx = text_of(h) if s2 == 200 else ""
        hits = re.findall(r"[^.]{0,90}(?:target|stop[ -]?loss)[^.]{0,60}", tx, re.I)[:3]
        print(f"R|   {ttl[:90]} | http {s2} | {len(tx)} chars", flush=True)
        for x in hits:
            print(f"R|     .. {x.strip()[:160]}", flush=True)
