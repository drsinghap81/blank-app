"""Forward test of the Top-down picks (1 Dec 2026, Amritpal: "How these stock basket of 27 has performed overall or will perform I need a
forward testing tracker"). Runs each night after tools/rotation_stocks.py (group-pulse.yml); no look-back, every number is what the app
showed that night.

Picks (same rule as the app's Markets screen): sector Leading or Improving vs the market index (rotation_tracker.json) > stock Leading or
Improving vs its sector (rotation_stocks.json) > a system buy or open trade on the stock (lvl 0/1 of the app's sysMap: ATH breakout /
open trade / month-week-day cup close, 9/21 new or open, tight-base breakout or broke out, IPO cup open, growth + momentum list).
Control ("Signals, no rotation"): every other stock in the same universe (the 40 largest per sector) with a system buy or open trade -
so the test answers "does the rotation chain pick better trades than taking the systems' signals anyway".

Two measures, both equal weight, prices = the latest close in <mk>/stock_weekly.json:
  basket  : a daily index of the stocks on each list (rebalanced nightly: a stock that drops off the list leaves at that close)
  entries : every stock from the night it joins to the night it leaves (still open = to the latest close), % and vs the market index
Output: data/scan/[us/|asx/]picks_log.json"""
import json
import os
import sys

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
MK = {"NSE": ("data/scan/", "NIFTY 50", "Nifty 50"), "US": ("data/scan/us/", "^GSPC", "S&P 500"), "ASX": ("data/scan/asx/", "^AXJO", "ASX 200")}
GOOD = ("Leading", "Improving")


def load(p):
    try:
        return json.load(open(p))
    except Exception:  # noqa: BLE001
        return None


def live_systems(d, mk):
    """symbol -> list of system labels with a buy (0) or open trade / list (1), the app's sysMap rules"""
    M = {}
    put = lambda s, t: M.setdefault(s, []).append(t) if t not in M.get(s, []) else None  # noqa: E731
    a = load(d + "ath.json") or {}
    for r in a.get("breakouts", []):
        put(r["symbol"], "ATH buy")
    for r in a.get("tracked", []):
        if r.get("status") == "open":
            put(r["symbol"], "ATH open")
    for k, n in (("month_close", "M"), ("week_close", "W"), ("day_close", "D")):
        for r in a.get(k, []):
            put(r["symbol"], n)
    t = load(d + "trend_scan.json") or {}
    for r in t.get("early", []):
        st = r.get("status") or ""
        if st.startswith("NEW"):
            put(r["symbol"], "9/21 buy")
        elif st == "open":
            put(r["symbol"], "9/21 open")
    for r in t.get("bases", []):
        st = r.get("status") or ""
        if st.startswith("BREAKOUT"):
            put(r["symbol"], "Base breakout")
        elif st != "base forming":
            put(r["symbol"], "Base broke out")
    for r in (load(d + "ipo.json") or {}).get("breakouts", []):
        if r.get("status") == "open":
            put(r["symbol"], "IPO buy")
    if mk == "NSE":
        for r in (load("data/scan/growth_mom.json") or {}).get("picks", []):
            put(r["symbol"], "G+M")
    return M


def lists(d, mk):
    T = load(d + "rotation_tracker.json"); D = load(d + "rotation_stocks.json")
    if not T or not D:
        return None
    sysm = live_systems(d, mk)
    picks, ctrl = {}, {}
    order = {"Leading": 0, "Improving": 1, "Weakening": 2, "Lagging": 3}
    for sec, x in sorted(D["rows"].items(), key=lambda kv: order.get((T["rows"].get(kv[0]) or {}).get("now"), 9)):
        sq = (T["rows"].get(sec) or {}).get("now")
        for s, v in x["stocks"].items():
            if s not in sysm or s in picks:
                continue
            if sq in GOOD and v["now"] in GOOD:
                picks[s] = dict(sec=sec, sq=sq, q=v["now"], sys=sysm[s]); ctrl.pop(s, None)
            elif s not in ctrl:
                ctrl[s] = dict(sec=sec, sq=sq, q=v["now"], sys=sysm[s])
    return picks, ctrl


def closes(d):
    W = load(d + "stock_weekly.json")
    return W["t"][-1], {k: v[-1] for k, v in W["s"].items() if v and v[-1]}


def bench_close(d, ix, day):
    h = pd.read_csv(d + "sector_hist.csv.gz", parse_dates=["Date"]); h = h[(h.INDEX == ix) & (h.Date <= pd.Timestamp(day))]
    return float(h.sort_values("Date").CLOSE.iloc[-1]) if len(h) else None


def step(L, name, now, px, bx, day):
    """one night for one list: basket index + entries"""
    B = L.setdefault(name, dict(nav=[], held={}, entries=[]))
    held = B["held"]
    if held and B["nav"]:                        # yesterday's holdings -> today's close
        rs = [px[s] / held[s] - 1 for s in held if s in px and held[s]]
        last = B["nav"][-1]
        B["nav"].append([day, round(last[1] * (1 + (sum(rs) / len(rs) if rs else 0)), 4), round(bx, 2), len(rs)])
    elif not B["nav"]:
        B["nav"].append([day, 100.0, round(bx, 2), len(now)])
    else:
        B["nav"].append([day, B["nav"][-1][1], round(bx, 2), 0])
    openE = {e["s"]: e for e in B["entries"] if e.get("out") is None}
    for s, e in openE.items():                   # left the list tonight
        if s not in now:
            e.update(out=day, p1=px.get(s, e.get("pl", e["p0"])), b1=bx)
    for s, info in now.items():                  # joined tonight
        if s not in openE and s in px:
            B["entries"].append(dict(s=s, d0=day, p0=px[s], b0=bx, sec=info["sec"], sq=info["sq"], q=info["q"], sys=info["sys"], out=None))
    for e in B["entries"]:
        if e.get("out") is None and e["s"] in px:
            e["pl"] = px[e["s"]]; e["bl"] = bx; e["sys"] = now.get(e["s"], {}).get("sys", e["sys"])
    B["held"] = {s: px[s] for s in now if s in px}


def summary(B):
    E = B["entries"]
    if not E:
        return {}
    r = [(e.get("p1", e.get("pl", e["p0"])) / e["p0"] - 1) * 100 for e in E]
    v = [ri - ((e.get("b1", e.get("bl", e["b0"])) / e["b0"] - 1) * 100) for ri, e in zip(r, E)]
    n0, n1 = B["nav"][0], B["nav"][-1]
    return dict(n=len(E), open=sum(1 for e in E if e.get("out") is None), avg=round(sum(r) / len(r), 2), avg_vs=round(sum(v) / len(v), 2),
                win=round(100 * sum(1 for x in r if x > 0) / len(r)), beat=round(100 * sum(1 for x in v if x > 0) / len(v)),
                basket=round(n1[1] - 100, 2), bench=round((n1[2] / n0[2] - 1) * 100, 2), since=n0[0], days=len(B["nav"]))


def main():
    for mk, (d, ix, bl) in MK.items():
        if not os.path.exists(d + "rotation_stocks.json"):
            continue
        got = lists(d, mk)
        if not got:
            continue
        day, px = closes(d); bx = bench_close(d, ix, day)
        if bx is None:
            print(mk, "no benchmark close"); continue
        path = d + "picks_log.json"; L = load(path) or dict(method=__doc__, bench=bl, lists={})
        if L.get("last") == day:
            print(mk, "already logged", day); continue
        picks, ctrl = got
        step(L["lists"], "picks", picks, px, bx, day); step(L["lists"], "control", ctrl, px, bx, day)
        L.update(last=day, bench=bl, method=__doc__, today=dict(picks=sorted(picks), control=len(ctrl)),
                 summary={k: summary(v) for k, v in L["lists"].items()})
        json.dump(L, open(path, "w"), separators=(",", ":"))
        print(mk, day, "picks", len(picks), "control", len(ctrl), L["summary"].get("picks"))


if __name__ == "__main__":
    main()
