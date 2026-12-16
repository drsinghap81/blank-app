"""16 Dec 2026 (Amritpal: "Exhaustively search all stock market analysts who publicly come on business channels or publish in economic
times or other media or social media. Make list of them and then track all calls they give").

Registry: tools/research/analysts.json (name -> firm where known), seeded with analysts who regularly give named calls in Indian business
media, plus names mined from headlines ("by X", "X recommends") - every run prints new names seen often so the registry keeps growing.
Backfill: for each analyst, Google News (India) month by month for the last MONTHS months, named outlets only; a headline counts as that
analyst's call only if it names the analyst, a side and NSE stock(s) (questions and buy/sell/hold round-ups left out). Scoring as in
calls_track.py: buy at the next session's open, hold 5 / 20 / 120 sessions by the headline's horizon, 0.4% cost, vs the Nifty 500.
Facts only (analyst, stock, date, side, outlet, link); no article text is kept. Prints R| lines; SAVE=1 writes data/research/analyst_calls.json."""
import json
import os
import re
import time
from collections import Counter
from datetime import date, timedelta, timezone
import email.utils
from urllib.parse import quote_plus

import numpy as np

import calls_track as CT

PILOT = os.environ.get("PILOT", "1") == "1"
MONTHS = int(os.environ.get("MONTHS", "3" if PILOT else "24"))
REG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "analysts.json")


def collect(N, A):
    C = {}; today = date.today(); mined = Counter()
    names = list(A)[:8] if PILOT else list(A)
    for k, nm in enumerate(names):
        n0 = len(C)
        for m in range(MONTHS):
            e = today - timedelta(days=30 * m); s = e - timedelta(days=30)
            u = f"https://news.google.com/rss/search?q={quote_plus(chr(34) + nm + chr(34) + f' stocks buy after:{s} before:{e + timedelta(days=1)}')}&hl=en-IN&gl=IN&ceid=IN:en"
            for it in CT.items(CT.fetch(u)):
                if it["source"] not in CT.OUTLETS:
                    continue
                ttl = re.sub(r"\s+-\s+[^-]+$", "", it["title"]).strip()
                mm = CT.EXPERT_RX.search(ttl)
                if mm:
                    mined[mm.group(1) or mm.group(2)] += 1
                if nm.lower().split()[-1] not in ttl.lower():
                    continue
                key = re.sub(r"[^a-z0-9]+", "", ttl.lower())[:100]
                if key in C:
                    continue
                p = CT.parse(ttl.replace(nm, " "), N)
                if not p:
                    continue
                try:
                    dt = email.utils.parsedate_to_datetime(it["date"]).astimezone(timezone(timedelta(hours=5, minutes=30)))
                except Exception:  # noqa: BLE001
                    continue
                p["who"] = nm
                C[key] = dict(p, at=dt.isoformat(), src=it["source"], title=ttl, link=it["link"])
            time.sleep(1.0)
        print(f"R| {k + 1}/{len(names)} {nm}: {len(C) - n0} calls", flush=True)
    new = [(x, c) for x, c in mined.most_common(60) if x not in A and c >= 3]
    print("R| names seen in headlines, not yet in the registry:", ", ".join(f"{x} ({c})" for x, c in new), flush=True)
    return list(C.values())


def main():
    A = json.load(open(REG)); N = CT.names()
    print(f"R| registry {len(A)} analysts, {MONTHS} months", flush=True)
    calls = collect(N, A)
    R = CT.evaluate(calls)
    if not len(R):
        return
    R = R[R.done]
    print(f"R| finished stock-calls {len(R)}", flush=True)
    rows = []
    for who, X in R.groupby("who"):
        t = X.ex.mean() / (X.ex.std(ddof=1) / np.sqrt(len(X))) if len(X) > 2 and X.ex.std() > 0 else 0
        rows.append((who, A.get(who, ""), len(X), (X.ret > 0).mean() * 100, X.ret.mean() * 100, X.ex.mean() * 100, (X.ex > 0).mean() * 100, t,
                     ", ".join(f"{h}:{len(g)}" for h, g in X.groupby("hz"))))
    rows.sort(key=lambda r: -r[5] if r[2] >= 20 else 1e9 - r[2])
    print("R| ===== by analyst (20+ finished calls first, best vs Nifty 500 first)", flush=True)
    for r in rows:
        print(f"R|   {r[0][:24]:24} {r[1][:18]:18} n {r[2]:4} | win {r[3]:3.0f}% | avg after cost {r[4]:+6.2f}% | vs Nifty 500 {r[5]:+6.2f}% "
              f"(beat {r[6]:3.0f}%, t {r[7]:+.1f}) | {r[8]}", flush=True)
    t = R.ex.mean() / (R.ex.std(ddof=1) / np.sqrt(len(R)))
    print(f"R| ALL analysts: n {len(R)} | win {(R.ret > 0).mean() * 100:.0f}% | avg {R.ret.mean() * 100:+.2f}% | vs Nifty 500 {R.ex.mean() * 100:+.2f}% "
          f"(beat {(R.ex > 0).mean() * 100:.0f}%, t {t:+.1f})", flush=True)
    for h, X in R.groupby("hz"):
        print(f"R|   horizon {h}: n {len(X)} | vs Nifty 500 {X.ex.mean() * 100:+.2f}% (beat {(X.ex > 0).mean() * 100:.0f}%)", flush=True)
    if os.environ.get("SAVE") == "1":
        os.makedirs("data/research", exist_ok=True)
        json.dump(dict(asof=str(date.today()), calls=calls), open("data/research/analyst_calls.json", "w"))


if __name__ == "__main__":
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
