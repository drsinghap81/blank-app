"""16 Dec 2026 (Amritpal: "All brokers and business channels provide calls on stocks ... check starting from today going backwards and
record and analyse these calls work or not").

Source: Google News RSS (India edition), week by week going back from today, named Indian business outlets only. The pilot showed that
headlines carry the stock(s), the side and who made the call ("Top 3 stocks to buy: X, Y, Z by Sumeet Bagadia", "Nuvama upgrades
IndiaMART to Buy"); the target and stop are inside the articles, so this measures the CALL ITSELF: buy at the next session's open
after the headline, hold for the call's horizon, compared with the Nifty 500 over the same days.
Horizon from the headline: short ("today", "tomorrow", day names, "intraday", "this week") = 5 sessions; long ("long term", year picks,
brokerage upgrade / initiate / target price) = 120 sessions; otherwise 20. Questions ("should you buy?") and "buy, sell or hold" round-ups
without a clear side are left out. Facts only (stock, date, side, who, outlet, link) - no article text is kept.
Prints R| lines (by horizon, side, outlet, analyst / broker, year) and writes data/research/calls_track.json when SAVE=1."""
import csv
import email.utils
import html
import json
import os
import re
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote_plus

import numpy as np
import pandas as pd
import requests
import yfinance as yf

UA = {"User-Agent": "Mozilla/5.0 (research; calls track)"}
OUTLETS = {"Moneycontrol", "The Economic Times", "ET Now", "Economic Times", "CNBC TV18", "CNBCTV18", "cnbctv18.com", "Business Standard",
           "Mint", "Livemint", "Financial Express", "The Financial Express", "Business Today", "NDTV Profit", "Zee Business", "BusinessLine",
           "The Hindu BusinessLine", "ETMarkets", "Hindustan Times", "Times of India", "The Times of India", "India Today", "News18",
           "Moneycontrol.com", "BQ Prime", "Trade Brains", "Goodreturns", "Upstox"}
QUERIES = ["stocks to buy target stop loss", "stocks to buy today", "stocks to buy tomorrow", "top stocks to buy expert",
           "upgrades to buy target price", "initiates coverage buy target", "downgrades to sell target", "brokerage buy rating stock",
           "stocks to buy for long term", "sell stock target stop loss"]
PILOT = os.environ.get("PILOT", "1") == "1"
WEEKS = int(os.environ.get("WEEKS", "8" if PILOT else "104"))
ALIAS = {"sbi": "SBIN", "state bank": "SBIN", "hul": "HINDUNILVR", "l t": "LT", "larsen": "LT", "m m": "M&M", "mahindra mahindra": "M&M",
         "tata motors": "TMPV", "dr reddy": "DRREDDY", "dr reddys": "DRREDDY", "icici pru": "ICICIPRULI", "hdfc life": "HDFCLIFE",
         "bajaj auto": "BAJAJ-AUTO", "infosys": "INFY", "tcs": "TCS", "ril": "RELIANCE", "reliance": "RELIANCE", "zomato": "ETERNAL",
         "eternal": "ETERNAL", "airtel": "BHARTIARTL", "bharti airtel": "BHARTIARTL", "vodafone idea": "IDEA", "paytm": "PAYTM",
         "nykaa": "NYKAA", "irctc": "IRCTC", "rvnl": "RVNL", "bel": "BEL", "hal": "HAL", "bhel": "BHEL", "ongc": "ONGC", "ntpc": "NTPC",
         "gail": "GAIL", "itc": "ITC", "lic": "LICI", "suzlon": "SUZLON", "ola electric": "OLAELEC", "swiggy": "SWIGGY", "kotak": "KOTAKBANK",
         "hdfc bank": "HDFCBANK", "icici bank": "ICICIBANK", "axis bank": "AXISBANK", "indusind": "INDUSINDBK", "maruti": "MARUTI",
         "eicher": "EICHERMOT", "hero motocorp": "HEROMOTOCO", "tata steel": "TATASTEEL", "jsw steel": "JSWSTEEL", "coal india": "COALINDIA",
         "indian hotels": "INDHOTEL", "indian hotel": "INDHOTEL", "bank of baroda": "BANKBARODA", "canara bank": "CANBK", "pnb": "PNB"}
BROKERS = ["Nuvama", "Motilal Oswal", "Kotak", "ICICI Securities", "ICICIdirect", "Jefferies", "Morgan Stanley", "CLSA", "Goldman Sachs", "Axis Securities",
           "Anand Rathi", "Geojit", "HDFC Securities", "Choice Broking", "Prabhudas Lilladher", "JM Financial", "Emkay", "Elara", "Antique",
           "Religare", "Sharekhan", "SBI Securities", "Bernstein", "Nomura", "Citi", "UBS", "Macquarie", "BofA", "JPMorgan", "Investec",
           "Phillip Capital", "PhillipCapital", "Centrum", "IIFL", "Nirmal Bang", "Ventura", "YES Securities", "Systematix", "MOFSL", "Bajaj Broking",
           "Mehta Equities", "LKP Securities", "Angel One", "5paisa", "Prabhudas", "Equirus", "InCred", "Ambit", "Dolat", "Monarch", "BNP Paribas",
           "HSBC", "Macquarie", "Kotak Neo", "Kotak Institutional", "Kotak Securities", "Swastika", "Asit C Mehta", "Choice"]
EXPERT_RX = re.compile(r"\bby ([A-Z][a-z]+(?: [A-Z][a-z]+){1,2})\b|\b([A-Z][a-z]+ [A-Z][a-z]+) (?:recommends|suggests|picks|bets)\b")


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


def norm(s):
    s = re.sub(r"\b(ltd|limited|co|corporation|corp|company|inds|shares?|stocks?)\b|[^a-z0-9 ]", " ", s.lower().replace("&", " "))
    return re.sub(r"\s+", " ", s).strip()


def names():
    N = {}
    for f in ("data/universe/niftytotalmarket.csv", "data/universe/nifty500.csv", "data/universe/fno_stocks.csv"):
        try:
            for r in csv.DictReader(open(f)):
                sym = (r.get("Symbol") or r.get("SYMBOL") or "").strip()
                nm = (r.get("Company Name") or r.get("NAME") or "").strip()
                if sym and len(sym) >= 5 and sym.isalpha():
                    N.setdefault(sym.lower(), sym)               # INDIAMART, LAURUSLABS
                if sym and nm:
                    k = norm(nm)
                    if len(k) >= 5:
                        N[k] = sym
                    k2 = " ".join(k.split()[:2])            # "indian hotels", "navin fluorine"
                    if len(k2) >= 8 and k2 not in N:
                        N[k2] = sym
        except Exception:  # noqa: BLE001
            pass
    N.update({norm(k): v for k, v in ALIAS.items()})
    N.update({"bank of india": "BANKINDIA", "coal india": "COALINDIA", "oil india": "OIL", "vodafone idea": "IDEA"})
    return N


def stocks_in(title, N):
    t = " " + norm(title) + " "
    found = []
    for k in sorted(N, key=len, reverse=True):
        if f" {k} " in t:
            found.append(N[k]); t = t.replace(f" {k} ", " # ")
    return list(dict.fromkeys(found))


def parse(title, N):
    tl = title.lower()
    if "?" in title or re.search(r"\bshould you\b|\bis it time\b|\bbuy,? sell,? or hold\b|\bbuy or sell\b", tl):
        return None
    buy = re.search(r"\b(buy|accumulate|add|outperform|overweight|upgrades?|top picks?|bets? on|picks)\b", tl)
    sell = re.search(r"\b(sell|reduce|underperform|underweight|downgrades?|short)\b", tl)
    if bool(buy) == bool(sell):
        return None
    side = "BUY" if buy else "SELL"
    who = [b for b in BROKERS if re.search(r"\b" + re.escape(b.lower()) + r"\b", tl)]
    t2 = title
    for b in who:                                         # "Kotak Neo picks ..." is not a Kotak Bank call
        t2 = re.sub(re.escape(b), " ", t2, flags=re.I)
    syms = stocks_in(t2, N)
    if not syms or len(syms) > 6:
        return None
    if re.search(r"\btoday\b|\btomorrow\b|\bintraday\b|\bthis week\b|\b(monday|tuesday|wednesday|thursday|friday)\b|\bon \d{1,2} [a-z]{3}\b|\bfor (mon|tue|wed|thu|fri)\b", tl):
        hz = "short"
    elif re.search(r"long[- ]term|\b20(2[5-9])\b|12[- ]month|upgrade|initiat|coverage|brokerage|rating|\bupside\b", tl):
        hz = "long"
    else:
        hz = "mid"
    m = EXPERT_RX.search(title)
    if m:
        who.append(m.group(1) or m.group(2))
    return dict(side=side, syms=syms, hz=hz, who=(who[0] if who else "unnamed"))


def collect(N):
    C = {}; today = date.today()
    for w in range(WEEKS):
        e = today - timedelta(days=7 * w); s = e - timedelta(days=7); n0 = len(C)
        for q in QUERIES:
            u = f"https://news.google.com/rss/search?q={quote_plus(q + f' after:{s} before:{e + timedelta(days=1)}')}&hl=en-IN&gl=IN&ceid=IN:en"
            for it in items(fetch(u)):
                if it["source"] not in OUTLETS:
                    continue
                ttl = re.sub(r"\s+-\s+[^-]+$", "", it["title"]).strip()
                key = re.sub(r"[^a-z0-9]+", "", ttl.lower())[:100]
                if key in C:
                    continue
                p = parse(ttl, N)
                if not p:
                    continue
                try:
                    dt = email.utils.parsedate_to_datetime(it["date"]).astimezone(timezone(timedelta(hours=5, minutes=30)))
                except Exception:  # noqa: BLE001
                    continue
                C[key] = dict(p, at=dt.isoformat(), src=it["source"], title=ttl, link=it["link"])
            time.sleep(1.2)
        print(f"R| week to {e}: {len(C) - n0} new calls (total {len(C)})", flush=True)
    return list(C.values())


HZ = {"short": 5, "mid": 20, "long": 120}


def evaluate(calls):
    syms = sorted({s for c in calls for s in c["syms"]})
    px = {}
    for i in range(0, len(syms), 80):
        chunk = [s + ".NS" for s in syms[i:i + 80]]
        try:
            D = yf.download(chunk, start="2022-06-01", auto_adjust=True, progress=False, group_by="ticker", threads=True)
        except Exception as ex:  # noqa: BLE001
            print("dl err", ex); continue
        for s in syms[i:i + 80]:
            try:
                x = D[s + ".NS"][["Open", "Close"]].dropna()
                if len(x) > 30:
                    px[s] = x
            except Exception:  # noqa: BLE001
                pass
    bm = yf.download("^CRSLDX", start="2022-06-01", auto_adjust=True, progress=False)
    bm = bm[["Open", "Close"]].droplevel(1, axis=1) if isinstance(bm.columns, pd.MultiIndex) else bm[["Open", "Close"]]
    print(f"R| prices for {len(px)} of {len(syms)} stocks; benchmark Nifty 500 {len(bm)} days", flush=True)
    rows = []
    for c in calls:
        at = datetime.fromisoformat(c["at"]); d0 = pd.Timestamp(at.date())
        if (at.hour, at.minute) >= (9, 10):          # published after the open: buy the next session's open
            d0 = d0 + pd.Timedelta(days=1)
        n = HZ[c["hz"]]
        for s in c["syms"]:
            x = px.get(s)
            if x is None:
                continue
            i = x.index.searchsorted(d0)
            if i >= len(x):
                continue
            j = i + n - 1; done = j < len(x); j = min(j, len(x) - 1)
            r = x.Close.iloc[j] / x.Open.iloc[i] - 1
            bi = bm.index.searchsorted(x.index[i]); bj = bm.index.searchsorted(x.index[j])
            if bi >= len(bm) or bj >= len(bm):
                continue
            b = bm.Close.iloc[bj] / bm.Open.iloc[bi] - 1
            sg = 1 if c["side"] == "BUY" else -1
            rows.append(dict(sym=s, day=str(x.index[i].date()), side=c["side"], hz=c["hz"], who=c["who"], src=c["src"], done=done,
                             ret=sg * r - 0.004, ex=sg * (r - b), yr=x.index[i].year))
    return pd.DataFrame(rows)


def report(R):
    R = R[R.done]
    def line(lab, X):
        if len(X) < 5:
            return
        t = X.ex.mean() / (X.ex.std(ddof=1) / np.sqrt(len(X))) if len(X) > 2 and X.ex.std() > 0 else 0
        print(f"R|   {lab:38} n {len(X):5} | win {(X.ret > 0).mean() * 100:3.0f}% | avg after 0.4% cost {X.ret.mean() * 100:+6.2f}% | "
              f"vs Nifty 500 {X.ex.mean() * 100:+6.2f}% (beat {(X.ex > 0).mean() * 100:3.0f}%, t {t:+.1f})", flush=True)
    print("R| ===== all finished calls", flush=True)
    line("all", R)
    for k in ("hz", "side", "yr"):
        print(f"R| ===== by {k}", flush=True)
        for v, X in sorted(R.groupby(k), key=lambda z: str(z[0])):
            line(f"{k}={v}", X)
    for k, top in (("src", 12), ("who", 25)):
        print(f"R| ===== by {k} (most calls first)", flush=True)
        for v, X in sorted(R.groupby(k), key=lambda z: -len(z[1]))[:top]:
            for hz, Y in X.groupby("hz"):
                line(f"{str(v)[:26]} · {hz}", Y)


def main():
    N = names(); print("R| names", len(N), "weeks", WEEKS, flush=True)
    calls = collect(N)
    by = defaultdict(int)
    for c in calls:
        by[(c["hz"], c["side"])] += len(c["syms"])
    print("R| calls", len(calls), "stock-calls", sum(by.values()), dict(by), flush=True)
    R = evaluate(calls)
    if len(R):
        report(R)
    if os.environ.get("SAVE") == "1":
        os.makedirs("data/research", exist_ok=True)
        json.dump(dict(asof=str(date.today()), calls=calls), open("data/research/calls_track.json", "w"), indent=0)


if __name__ == "__main__":
    main()
