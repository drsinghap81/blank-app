"""Daily analyst-call log (17 Dec 2026, Amritpal: build the daily collector and scoreboard).

Every run reads the market feeds of Indian business outlets (Economic Times, Mint, Moneycontrol, CNBC TV18, Business Standard),
opens each article that looks like a stock call ("stocks to buy", "upgrades", "target price", ...) and records every call in the
article text: who (analyst or brokerage), stock, side, the entry, target and stop they gave, the horizon, outlet, link and time.
Facts only - no article text is kept.

Scoring (same run, every call not yet finished): buy at the open of the first session after the article (published before 09:10 IST
= that day's open); then day by day until the horizon: stop hit -> out at the stop, target hit -> out at the target (both in one day
= stop, the cautious reading; a gap through either = out at that open); at the horizon, out at the close. 0.4% round-trip cost.
Compared with the Nifty 500 over the same days. Horizon: today / tomorrow / intraday / a weekday = 5 sessions; short / near term,
swing, weeks = 20; long term, brokerage ratings, upgrades / initiations, 12-month targets = 120; otherwise 20 when a stop is given,
else 120.
Writes data/calls/log.json. The app's Calls page builds the scoreboard from it."""
import email.utils
import html
import json
import os
import re
import sys
import time
import zlib
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "research"))
import calls_track as CT  # noqa: E402

OUT = "data/calls/log.json"
REG = "tools/research/analysts.json"
IST = timezone(timedelta(hours=5, minutes=30))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
      "Accept-Language": "en-IN,en;q=0.9"}
FEEDS = {
    "Moneycontrol": ["https://www.moneycontrol.com/rss/buzzingstocks.xml", "https://www.moneycontrol.com/rss/marketreports.xml",
                     "https://www.moneycontrol.com/rss/latestnews.xml"],
    "Economic Times": ["https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
                       "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms"],
    "Mint": ["https://www.livemint.com/rss/markets"],
    "Business Standard": ["https://www.business-standard.com/rss/markets-106.rss"],
    "CNBC TV18": ["https://www.cnbctv18.com/commonfeeds/v1/cne/rss/market.xml"],
}
LOOKS = re.compile(r"stocks? to (buy|sell)|stock picks?|\bpicks?\b|recommend|target price|price target|check target|top bets?|trading guide|"
                   r"trading ideas?|technical (picks|calls)|upgrade|downgrade|initiates?|coverage|buy rating|sell rating|bets? on|"
                   r"\bbuy\b|\bsell\b|\bstop[ -]?loss\b|\boutperform|\boverweight|\bunderweight", re.I)
SKIP = re.compile(r"\bIPO\b|mutual fund|\bNFO\b|gold|silver|crude|bitcoin|crypto|rupee", re.I)
V = r"(\d{1,3}(?:,\s?\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
NUM = r"(?:Rs\.?|₹|INR)\s*" + V
TGT = re.compile(r"target(?:\s+price)?s?\s*(?:of|at|to|is|:|-|around|near)?\s*(?:Rs\.?|₹|INR)?\s*" + V, re.I)
STP = re.compile(r"stop[ -]?loss\s*(?:of|at|is|:|-|around|near|below|above)?\s*(?:Rs\.?|₹|INR)?\s*" + V, re.I)
ENT = re.compile(r"(?:\bat|\baround|\bnear|\bCMP|\brange|\bbuy(?:ing)? (?:zone|range)|\bentry)\s*:?\s*(?:of\s*)?" + NUM, re.I)
RATING = re.compile(r"\bto\s+['‘’\"]?(buy|accumulate|add|outperform|overweight|sell|reduce|underperform|underweight|hold|neutral|market[ -]perform|equal[ -]weight)", re.I)
BUYW = re.compile(r"\b(buy|buying|accumulate|add|outperform|overweight|upgrad\w*|long)\b", re.I)
SELLW = re.compile(r"\b(sell|selling|short|reduce|underperform|underweight)\b", re.I)
TITLE_RX = re.compile(r"\b([A-Z][a-z]+(?: [A-Z][a-z]+){1,2})(?:,| of| from| at)\s+(?:the\s+)?(?:[A-Z][\w&.'\-]*\s*){0,6}?"
                      r"(?:Securities|Broking|Capital|Financial|Research|Equities|Investments?|Wealth|Advisors|Stock Broking|Global|Ventures|Direct)\b")
NOTNAME = re.compile(r"\b(Research|Technical|Senior|Head|Analyst|Vice|President|Director|Chief|Market|Markets|Equity|Fund|Derivatives|"
                     r"Strategist|Officer|Manager|Associate|Retail|Institutional|Wealth|Capital|Securities|Broking|India|Limited|Group|Desk)\b")
PERSON_RX = re.compile(r"\b([A-Z][a-z]+(?: [A-Z]\.?)?(?: [A-Z][a-z]+){1,2}),\s+(?:the\s+)?(?:[A-Za-z&.\-]+,?\s*){0,8}?"
                       r"(?:Analyst|Research|Head|VP|AVP|SVP|Director|Strategist|Manager|CEO|Founder|Partner|Chief|President|Officer)\b")
STOPTOK = {"ltd", "limited", "co", "corporation", "corp", "company", "inds", "share", "shares", "stock", "stocks"}


def get(u, tries=2):
    for k in range(tries):
        try:
            r = requests.get(u, headers=UA, timeout=25)
            if r.status_code == 200:
                return r.content.decode("utf-8", "replace")
            if r.status_code in (403, 404):
                return ""
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2 * (k + 1))
    return ""


def feed_items():
    seen = {}
    for outlet, urls in FEEDS.items():
        for u in urls:
            for it in re.findall(r"(?is)<item>(.*?)</item>", get(u)):
                g = lambda k: html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(f"(?is)<{k}[^>]*>(.*?)</{k}>", it) or [None, ""])[1])).strip()  # noqa: E731
                t, l, d = g("title"), g("link"), g("pubDate")
                if not l or l in seen or not LOOKS.search(t) or SKIP.search(t):
                    continue
                try:
                    at = email.utils.parsedate_to_datetime(d).astimezone(IST)
                except Exception:  # noqa: BLE001
                    continue
                if at < datetime.now(IST) - timedelta(days=4):                     # feeds sometimes carry years-old items
                    continue
                seen[l] = dict(title=t, link=l, at=at, src=outlet)
    return list(seen.values())


def body_text(h):
    """Article body: JSON-LD articleBody when the page has it (keeps sidebars out), else the page text."""
    best = ""
    for s in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', h):
        for m in re.finditer(r'"articleBody"\s*:\s*"((?:[^"\\]|\\.)*)"', s):
            try:
                b = json.loads('"' + m.group(1) + '"')
            except Exception:  # noqa: BLE001
                b = m.group(1)
            if len(b) > len(best):
                best = b
    if len(best) < 300:
        h2 = re.sub(r"(?is)<(script|style|noscript|header|footer|nav|aside)[^>]*>.*?</\1>", " ", h)
        best = re.sub(r"<[^>]+>", " ", h2)
        tt = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", h)
        if tt:
            k = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", tt.group(1)))).strip()[:50]
            i = best.rfind(k) if k else -1
            best = best[i:] if i >= 0 else best
        cut = re.search(r"Disclaimer|Disclosure:|Also read|Trending Topics|First Published|Read More News", best[200:])
        best = best[:200 + cut.start()] if cut else best[:9000]
    best = html.unescape(html.unescape(best))
    best = re.sub(r"<[^>]+>", " ", best)
    return re.sub(r"\s+", " ", best).strip()


ACRO_SKIP = {"BSE", "NSE", "MCX", "SEBI", "RBI", "IPO", "CMP", "RSI", "EMA", "SMA", "MACD", "FII", "DII", "GDP", "CEO", "CFO", "IST", "USD", "INR",
             "FY", "EPS", "PE", "ROE", "AI", "IT", "US", "UK", "EU", "OI", "PCR", "ATH", "QIP", "OFS", "NBFC", "PSU"}


def mentions(text, N, brokers, syms):
    """(start, end, SYMBOL) for every stock name in the text: company names / aliases, plus upper-case NSE symbols (GSPL, HAL).
    A match that is exactly a brokerage name (Motilal Oswal, ICICI Securities) is a firm, not a stock call."""
    toks = [(m.start(), m.end(), m.group(0).lower(), m.group(0)) for m in re.finditer(r"[A-Za-z0-9]+", text)]
    toks = [x for x in toks if x[2] not in STOPTOK]
    out, i = [], 0
    while i < len(toks):
        for n in (5, 4, 3, 2, 1):
            if i + n > len(toks):
                continue
            k = " ".join(x[2] for x in toks[i:i + n])
            if k in N and not (n == 1 and toks[i][2].isdigit()):
                if k not in brokers:
                    out.append((toks[i][0], toks[i + n - 1][1], N[k]))
                i += n; break
            if n == 1 and toks[i][3] in syms and toks[i][3].isupper() and len(toks[i][3]) >= 3 and toks[i][3] not in ACRO_SKIP:
                out.append((toks[i][0], toks[i][1], toks[i][3])); i += 1; break
        else:
            i += 1
    return out


def num(s):
    try:
        return float(re.sub(r"[,\s]", "", s).rstrip("."))
    except Exception:  # noqa: BLE001
        return None


def horizon(title, intro, ctx, has_stop, broker):
    """title sets the article's horizon, the intro can only say "for short term / swing"; ctx = the words around this stock."""
    t, c = title.lower(), ctx.lower()
    h = t + " " + " ".join(re.findall(r"(?:for|in the) (?:short|near)[- ]term|swing trad\w*|positional", intro.lower()))
    if (broker and not has_stop) or re.search(r"long[- ]term|12[- ]month|one year|1-year|\b(fy2[6-9]|fy3\d)\b|initiat|coverage|upgrad|downgrad|"
                                              r"outperform|overweight|underweight|underperform|\brating\b", c):
        return "long"
    if re.search(r"\bintraday\b|\btoday\b|\bday trad", h):
        return "short"
    if re.search(r"\btomorrow\b|\b(monday|tuesday|wednesday|thursday|friday)\b", h) and not re.search(r"short[- ]term|swing|positional|near[- ]term", h):
        return "short"
    if re.search(r"short[- ]term|near[- ]term|swing|positional|\bweeks?\b|momentum pick", h + " " + c) or has_stop:
        return "mid"
    return "long"


def extract(art, text, N, who_names):
    title = art["title"]
    if "?" in title and not re.search(r"target|stop", title, re.I):
        return []
    brokers = {CT.norm(x) for x in CT.BROKERS}
    M = mentions(text, N, brokers, set(N.values()))
    spans = [(p, e) for p, e, _ in M]
    inside = lambda q: any(p <= q < e for p, e in spans)  # noqa: E731
    low = text.lower()
    dyn = {m.group(1) for m in PERSON_RX.finditer(text) if not NOTNAME.search(m.group(1)) and not CT.stocks_in(m.group(1), N)}
    people = sorted((m.start(), nm) for nm in set(who_names) | dyn for m in re.finditer(r"\b" + re.escape(nm.lower()) + r"\b", low))
    marks = [m.start() for m in re.finditer(r"\b\d{1,2} / \d{1,2}\b", text)]
    blk = lambda q: sum(1 for x in marks if x <= q)  # noqa: E731
    firms = sorted((m.start(), b) for b in sorted(CT.BROKERS, key=len) for m in re.finditer(r"\b" + re.escape(b.lower()) + r"\b", low) if not inside(m.start()))
    firms = sorted({q: b for q, b in firms}.items())                               # longest name per position ("Choice Broking", not "Choice")
    tm = CT.EXPERT_RX.search(title)
    calls = []
    for k, (p, e, sym) in enumerate(M):
        nxt = M[k + 1][0] if k + 1 < len(M) and M[k + 1][2] != sym else len(text)
        w = text[e:min(nxt, e + 420)]
        mt = TGT.search(w)
        if not mt:
            continue
        tg = num(mt.group(1))
        ms = STP.search(w); sl = num(ms.group(1)) if ms else None
        me = ENT.search(w[:mt.start()]) or ENT.search(text[max(0, p - 60):p])
        en = num(me.group(1)) if me else None
        ctx = text[max(0, p - 140):e] + " " + w[:mt.end()]
        vb = re.search(r"\b(buy|accumulate|add|sell|short)\s*(?:shares of\s*)?$", text[max(0, p - 30):p], re.I)
        rr = list(RATING.finditer(text[max(0, p - 140):e])); ra = RATING.search(w[:mt.end()])
        r = ra or (rr[-1] if rr else None)
        if vb:
            side = "SELL" if vb.group(1).lower() in ("sell", "short") else "BUY"
        elif r:
            side = "BUY" if r.group(1).lower() in ("buy", "accumulate", "add", "outperform", "overweight") else \
                   "SELL" if r.group(1).lower() in ("sell", "reduce", "underperform", "underweight") else None
        else:
            b_, s_ = BUYW.search(ctx), SELLW.search(ctx)
            side = "BUY" if b_ and not s_ else "SELL" if s_ and not b_ else None
        if tg and en and side and (tg > en) != (side == "BUY"):
            side = None                                                              # target on the wrong side of the entry
        if side is None and tg and en and sl and (tg > en > sl or tg < en < sl):
            side = "BUY" if tg > en else "SELL"
        if not side or not tg:
            continue
        if en and not (0.5 < tg / en < 3):
            continue
        if sl and en and not (0.5 < sl / en < 1.5):
            sl = None
        if len(marks) >= 3:                                                         # slideshow: the analyst is named inside the same slide
            pb = [x for x in people if blk(x[0]) == blk(p) and x[0] <= p]; pa = [x for x in people if blk(x[0]) == blk(p) and x[0] > p]
        else:
            pb = [x for x in people if p - 2500 <= x[0] <= p]; pa = [x for x in people if p < x[0] <= e + 200]
        fb = [x for x in firms if p - 400 <= x[0] <= p]; fa = [x for x in firms if p < x[0] <= e + 200]
        if len(marks) >= 3:
            fb = [x for x in fb if blk(x[0]) == blk(p)]
            fa = [x for x in firms if blk(x[0]) == blk(p) and x[0] > p]
            pb = pb or pa[:1]
        if pb and fb and fb[-1][0] > pb[-1][0] + 300:                                 # a firm named right before the stock beats a person far back
            pb = []
        person = pb[-1][1] if pb else None if fb else pa[0][1] if pa else (tm.group(1) or tm.group(2)) if tm else None
        firm = fb[-1][1] if fb else fa[0][1] if fa else None
        who = person or firm or "unnamed"
        broker = (firm and not person) or bool(re.search(r"brokerage|upgrad|downgrad|initiat|coverage|outperform|overweight", ctx, re.I))
        hz = horizon(title, text[:700], text[max(0, p - 60):e] + " " + w[:mt.end() + 80], sl is not None, broker)
        calls.append(dict(sym=sym, side=side, entry=en, target=tg, stop=sl, hz=hz, who=who, firm=firm))
    seen, out = set(), []
    for c in calls:                                                                  # one call per stock per article
        if c["sym"] not in seen:
            seen.add(c["sym"]); out.append(c)
    return out[:12]


HZ = {"short": 5, "mid": 20, "long": 120}


def score(log):
    import yfinance as yf
    todo = [c for c in log if c.get("status") in (None, "open")]
    log[:] = [c for c in log if c.get("status") != "bad" or c.get("note")]
    if not todo:
        return
    syms = sorted({c["sym"] for c in todo})
    start = min(c["at"][:10] for c in todo)
    start = str(date.fromisoformat(start) - timedelta(days=5))
    px = {}
    for i in range(0, len(syms), 80):
        ch = [s + ".NS" for s in syms[i:i + 80]]
        try:
            D = yf.download(ch, start=start, auto_adjust=False, progress=False, group_by="ticker", threads=True)
        except Exception as ex:  # noqa: BLE001
            print("dl err", ex); continue
        for s in syms[i:i + 80]:
            try:
                x = (D[s + ".NS"] if len(ch) > 1 else D.droplevel(1, axis=1) if isinstance(D.columns, pd.MultiIndex) else D)[["Open", "High", "Low", "Close"]].dropna()
                if len(x):
                    px[s] = x
            except Exception:  # noqa: BLE001
                pass
    bm = yf.download("^CRSLDX", start=start, auto_adjust=False, progress=False)
    if isinstance(bm.columns, pd.MultiIndex):
        bm = bm.droplevel(1, axis=1)
    bm = bm[["Open", "Close"]].dropna()
    for c in todo:
        x = px.get(c["sym"])
        if x is None or not len(bm):
            continue
        at = datetime.fromisoformat(c["at"]); d0 = pd.Timestamp(at.date())
        if (at.hour, at.minute) >= (9, 10):
            d0 += pd.Timedelta(days=1)
        i = x.index.searchsorted(d0)
        if i >= len(x):
            continue
        sg = 1 if c["side"] == "BUY" else -1
        o = float(x.Open.iloc[i]); n = HZ[c["hz"]]; tg, sl = c.get("target"), c.get("stop")
        lo_, hi_ = (0.6, 1.8) if c["hz"] == "long" else (0.85, 1.25)
        en = c.get("entry")
        if not tg or not (lo_ < tg / o < hi_) or (c["hz"] != "long" and ((tg > o) != (sg > 0) or (en and abs(en / o - 1) > 0.08))):
            c["status"] = "bad"; c["note"] = "target does not fit the price - left out"; continue
        if sl and not (0.5 < sl / o < 1.5):
            sl = None
        ex, how, j = None, None, i
        for j in range(i, min(i + n, len(x))):
            op, hi, lo = float(x.Open.iloc[j]), float(x.High.iloc[j]), float(x.Low.iloc[j])
            if sl and (lo <= sl if sg > 0 else hi >= sl):
                ex, how = ((op if (op <= sl if sg > 0 else op >= sl) and j > i else sl), "stop"); break
            if tg and (hi >= tg if sg > 0 else lo <= tg):
                ex, how = ((op if (op >= tg if sg > 0 else op <= tg) and j > i else tg), "target"); break
        if ex is None:
            j = min(i + n - 1, len(x) - 1)
            ex = float(x.Close.iloc[j]); how = "time" if i + n - 1 < len(x) else "open"
        r = ex / o - 1
        bi = bm.index.searchsorted(x.index[i]); bj = min(bm.index.searchsorted(x.index[j]), len(bm) - 1)
        b = float(bm.Close.iloc[bj] / bm.Open.iloc[min(bi, len(bm) - 1)] - 1)
        c.update(day=str(x.index[i].date()), px0=round(o, 2), last=str(x.index[j].date()), exit=round(ex, 2), status=how,
                 ret=round((sg * r - 0.004) * 100, 2), vs=round(sg * (r - b) * 100, 2), held=int(j - i + 1))


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    try:
        D = json.load(open(OUT))
    except Exception:  # noqa: BLE001
        D = {"calls": [], "seen": []}
    seen = D.get("seen") if isinstance(D.get("seen"), dict) else {}
    reg = json.load(open(REG))
    who_names = set(reg) | set(D.get("mined", {}))
    N = CT.names()
    arts = feed_items()
    print(f"R| feeds: {len(arts)} call-like articles, {sum(a['link'] not in seen for a in arts)} new", flush=True)
    new = 0
    mined = D.get("mined", {})
    for a in arts:
        if a["link"] in seen:
            continue
        h = get(a["link"]); time.sleep(0.7)
        if not h:
            continue
        seen[a["link"]] = a["at"].date().isoformat()
        text = body_text(h)
        for m in TITLE_RX.finditer(text):                                          # "Nagaraj Shetti of HDFC Securities"
            nm = m.group(1)
            if len(nm.split()) >= 2 and not NOTNAME.search(nm) and not CT.stocks_in(nm, N) and nm not in reg:
                mined[nm] = mined.get(nm, 0) + 1
                who_names.add(nm)
        for c in extract(a, text, N, who_names):
            c.update(at=a["at"].isoformat(), src=a["src"], title=a["title"][:160], link=a["link"],
                     id=f"{a['at']:%Y%m%d}-{c['sym']}-{zlib.crc32(a["link"].encode()) % 10**6}")
            D["calls"].append(c); new += 1
    print(f"R| new calls logged: {new}; total {len(D['calls'])}", flush=True)
    score(D["calls"])
    D.update(asof=datetime.now(IST).isoformat(timespec="minutes"), seen={k: v for k, v in seen.items() if v >= str(date.today() - timedelta(days=10))}, mined=mined,
             method="Buy at the next session's open after the article; out at the stop or target if hit (stop first when both in one day), "
                    "else at the close after 5 / 20 / 120 sessions (today-tomorrow / short-mid term / long term or brokerage rating). "
                    "0.4% cost. vs = return minus the Nifty 500 over the same days.")
    json.dump(D, open(OUT, "w"), separators=(",", ":"))
    fin = [c for c in D["calls"] if c.get("status") in ("target", "stop", "time")]
    print(f"R| finished {len(fin)}, open {sum(c.get('status') == 'open' for c in D['calls'])}", flush=True)


if __name__ == "__main__":
    main()
