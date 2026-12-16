"""16 Dec 2026 (Amritpal: "All brokers and business channels provide calls on stocks ... check starting from today going backwards and
record and analyse these calls work or not"). PILOT: can public news headlines give us dated stock calls (stock, buy/sell, target, stop,
who made it) far enough back? Google News RSS search with after:/before: windows, named Indian business outlets only. Prints R| lines:
per window how many items, how many parsed into a call, and samples. Facts only (stock, date, numbers, outlet, analyst / broker name,
link) - no article text is kept."""
import csv
import html
import os
import re
import time
from datetime import date, timedelta
from urllib.parse import quote_plus

import requests

UA = {"User-Agent": "Mozilla/5.0 (research; calls pilot)"}
OUTLETS = {"Moneycontrol", "The Economic Times", "ET Now", "Economic Times", "CNBC TV18", "CNBCTV18", "cnbctv18.com", "Business Standard",
           "Mint", "Livemint", "Financial Express", "The Financial Express", "Business Today", "NDTV Profit", "Zee Business", "BusinessLine",
           "The Hindu BusinessLine", "ETMarkets", "Hindustan Times", "Times of India", "The Times of India", "India Today", "News18"}
QUERIES = ["buy target stop loss", "stocks to buy target price", "sell target stop loss stock", "brokerage buy rating target price"]
PILOT = os.environ.get("PILOT", "1") == "1"


def fetch(url):
    for k in range(3):
        try:
            r = requests.get(url, headers=UA, timeout=30)
            if r.status_code == 200:
                return r.content.decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            print("retry", e)
        time.sleep(3 * (k + 1))
    return ""


def items(xml):
    for it in re.findall(r"<item>(.*?)</item>", xml, re.S):
        g = lambda k: html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(f"<{k}[^>]*>(.*?)</{k}>", it, re.S) or [None, ""])[1])).strip()  # noqa: E731
        yield dict(title=g("title"), link=g("link"), date=g("pubDate"), source=re.sub(r"<[^>]+>", "", g("source")))


def names():
    N = {}
    for f in ("data/universe/niftytotalmarket.csv", "data/universe/nifty500.csv", "data/universe/fno_stocks.csv"):
        try:
            for r in csv.DictReader(open(f)):
                sym = (r.get("Symbol") or r.get("SYMBOL") or "").strip()
                nm = (r.get("Company Name") or r.get("NAME") or "").strip()
                if not sym:
                    continue
                N[sym.lower()] = sym
                if nm:
                    k = re.sub(r"\b(ltd|limited|india|of|the|and|co|corporation|corp|company|industries|inds)\b|[^a-z0-9 ]", " ", nm.lower())
                    k = re.sub(r"\s+", " ", k).strip()
                    if len(k) >= 3:
                        N[k] = sym
        except Exception:  # noqa: BLE001
            pass
    return N


NUM = r"(?:rs\.?|₹|inr)?\s*([0-9][0-9,]*(?:\.[0-9]+)?)"


def parse(title, N):
    t = title.lower()
    side = "BUY" if re.search(r"\b(buy|accumulate|add|outperform|overweight)\b", t) else "SELL" if re.search(r"\b(sell|reduce|underperform|short)\b", t) else None
    tg = re.search(r"target(?: price)?(?: of| at| to)?\s*" + NUM, t)
    sl = re.search(r"stop[- ]?loss(?: of| at)?\s*" + NUM, t)
    clean = re.sub(r"[^a-z0-9 ]", " ", t)
    hit = None
    for k, sym in N.items():
        if len(k) >= 4 and re.search(r"\b" + re.escape(k) + r"\b", clean):
            if not hit or len(k) > len(hit[0]):
                hit = (k, sym)
    return dict(side=side, sym=hit[1] if hit else None, target=float(tg.group(1).replace(",", "")) if tg else None,
                stop=float(sl.group(1).replace(",", "")) if sl else None)


def main():
    N = names(); print("R| names", len(N), flush=True)
    today = date.today()
    starts = [today - timedelta(days=d) for d in ((7, 60, 180, 365, 540, 730, 1095) if PILOT else range(7, 1100, 7))]
    tot = dict(items=0, outlet=0, call=0, full=0)
    for s in starts:
        e = s + timedelta(days=7); w = dict(items=0, outlet=0, call=0, full=0); ex = []
        for q in QUERIES:
            u = f"https://news.google.com/rss/search?q={quote_plus(q + f' after:{s} before:{e}')}&hl=en-IN&gl=IN&ceid=IN:en"
            seen = set()
            for it in items(fetch(u)):
                w["items"] += 1
                if it["source"] not in OUTLETS:
                    continue
                ttl = re.sub(r"\s+-\s+[^-]+$", "", it["title"]).strip()
                if ttl in seen:
                    continue
                seen.add(ttl); w["outlet"] += 1
                p = parse(ttl, N)
                if p["sym"] and p["side"]:
                    w["call"] += 1
                    if not p["target"] and len(ex) < 8:
                        ex.append(f"NO-TGT {p['side']} {p['sym']} | {it['source']} | {ttl[:140]}")
                    if p["target"]:
                        w["full"] += 1
                        if len(ex) < 10:
                            ex.append(f"{p['side']} {p['sym']} tgt {p['target']} sl {p['stop']} | {it['source']} | {ttl[:110]}")
            time.sleep(1.5)
        for k in tot:
            tot[k] += w[k]
        print(f"R| week {s}: items {w['items']} outlet {w['outlet']} stock+side {w['call']} with target {w['full']}", flush=True)
        for x in ex:
            print("R|    ", x, flush=True)
    print("R| TOTAL", tot, flush=True)


if __name__ == "__main__":
    main()
