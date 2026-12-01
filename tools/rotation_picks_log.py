"""Forward test of the Top-down picks (1 Dec 2026, Amritpal: "How these stock basket of 27 has performed overall or will perform I need a
forward testing tracker"). Runs each night after tools/rotation_stocks.py (group-pulse.yml); no look-back, every number is what the app
showed that night.

Picks (1 Dec 2026, replaces the first sector-chain rule): live system signals (lvl 0/1 of the app's sysMap: ATH breakout / open trade /
month-week-day cup close, 9/21 new or open, tight-base breakout or broke out, IPO cup open, growth + momentum list) whose INDUSTRY is
tier 1 (genuine turn) or 2 (strong breadth) - the top of the app's "Signals in top-down order". Control: every other live signal
(tiers 3-4), so the test answers "do the top tiers beat the systems' other signals".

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


def tiers(d, mk):
    """1 Dec 2026 (Amritpal: "so app provides me a list to trade based on this"): the app's rtTiers - industry tier per stock.
    1 genuine turn (Improving + strong quarterly / steady Pulse), 2 strong breadth (Leading/Weakening + high quarterly Pulse), 3 rest,
    4 false dawn (weak Pulse that suddenly rose). India = NSE official industries, others = the scan's groups; >= 4 liquid members."""
    G = load(d + "group_pulse.json") or {}
    src = [dict(r, g=r["basic"], nl=r.get("n_liquid")) for r in (G.get("nse") or {}).get("rows", [])] if mk == "NSE" else [dict(r, g=r["group"], nl=r.get("n")) for r in G.get("rows", [])]
    rows = [r for r in src if (r.get("nl") or 0) >= 4 and all(r.get(k) is not None for k in ("p1w", "p1m", "p1q"))]
    if not rows:
        return {}
    def pr(k):
        v = sorted(r[k] for r in rows)
        return lambda x: (sum(1 for y in v if y < x) / (len(v) - 1)) if len(v) > 1 else 0.5
    PQ, PM = pr("p1q"), pr("p1m"); out = {}
    for r in rows:
        qr, mr = PQ(r["p1q"]), PM(r["p1m"]); w, m, q3 = r["p1w"], r["p1m"], r["p1q"]
        bld = w > m > q3 and w - q3 >= 10; fad = w < m < q3 and q3 - w >= 10
        lane = ("Weak rising" if bld else "Weak") if mr <= 0.4 else "Building" if bld else "Fading" if fad else "Steady" if mr >= 0.6 else "Mid"
        q = (r.get("rrg") or {}).get("now"); ql = "high" if qr >= 0.6 else "low" if qr <= 0.4 else "mid"
        tier = 4 if lane == "Weak rising" else 1 if q == "Improving" and (lane == "Steady" or ql == "high") else 2 if q in ("Leading", "Weakening") and ql == "high" else 3
        for mbr in r.get("members", []):
            out[mbr["symbol"]] = dict(sec=r["g"], sq=q, q=ql, tier=tier)
    return out


def lists(d, mk):
    """picks = live system signals in tiers 1-2 (the top of the app's 'Signals in top-down order'); control = the other live signals"""
    sysm = live_systems(d, mk); T = tiers(d, mk)
    if not sysm:
        return None
    picks, ctrl = {}, {}
    for s, sy in sysm.items():
        t = T.get(s) or dict(sec="", sq=None, q=None, tier=3)
        (picks if t["tier"] in (1, 2) else ctrl)[s] = dict(sec=t["sec"], sq=t["sq"], q=t["q"], sys=sy, tier=t["tier"])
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
        if not os.path.exists(d + "group_pulse.json"):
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
