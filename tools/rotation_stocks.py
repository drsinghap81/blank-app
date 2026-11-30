"""Stock-level rotation tracker (1 Dec 2026, Amritpal: "Similarly come a level down to stocks in each and replicate same graph").
For every sector on the rotation tracker, its member stocks vs THAT SECTOR'S INDEX (which stocks lead the sector), with the same weekly
formulas as tools/sector_rrg.py tracker(): RS-ratio = 100 x RS / 10-week avg, momentum = 3-week avg of 100 x ratio / last week's;
path, weeks in the quadrant, points vs the sector since Improving / Leading (current cycle), re-entry (Weakening -> Leading in the last
2 weeks). The line is WEEKLY (Friday closes from <mk>/stock_weekly.json, 62 weeks), % vs the sector since the window start.
Members: India = the approximate Nifty 500 membership in tools/sector_weights.py nse_members(); US = us_meta sector_index (SPDR sector
ETFs), ASX = asx_meta sector_index (S&P/ASX 200 sector indices), only stocks the app scans; largest 40 by market value per sector.
Information only - stock-level rotation is not backtested. Output: data/scan/[us/|asx/]rotation_stocks.json"""
import json
import os
import sys

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
from sector_rrg import NAMES, tracker  # noqa: E402

TOP = 40
AB = {"Leading": "L", "Improving": "I", "Weakening": "W", "Lagging": "G"}


def weekly_stocks(d):
    W = json.load(open(d + "stock_weekly.json"))
    t = pd.to_datetime(W["t"])
    return pd.DataFrame({k: pd.Series(v[-len(t):], index=t[-len(v):]) for k, v in W["s"].items()}).sort_index()


def caps(path):
    try:
        return {k: float(v["mc"]) for k, v in json.load(open(path))["s"].items() if v.get("mc")}
    except Exception:  # noqa: BLE001
        return {}


def build(d, members, idx_of, names, bench_lab):
    S = weekly_stocks(d); t = S.index; part = t[-1].weekday() != 4
    H = pd.read_csv(d + "sector_hist.csv.gz", parse_dates=["Date"]).pivot_table(index="Date", columns="INDEX", values="CLOSE").sort_index()
    mc = caps(d + "fundamentals.json")
    rows = {}
    for nm, syms in members.items():
        ix = idx_of.get(nm)
        if ix not in H.columns:
            continue
        b = H[ix].dropna().reindex(t, method="ffill")           # the sector index on each stock Friday
        L = sorted([s for s in syms if s in S.columns], key=lambda s: -mc.get(s, 0))[:TOP]
        if not L or b.isna().sum() > 5:
            continue
        C = S[L]
        try:
            T = tracker(C, b, C, b, {s: s for s in L}, part=part, weeks=26)   # a part week (last date not a Friday) gets no quadrant yet
        except Exception as e:  # noqa: BLE001
            print("skip", nm, e); continue
        t26 = [str(x.date()) for x in t[-27:]]
        st = {}
        for s, r in T.items():
            ln = [round(x[1], 1) for x in r["line"]][-27:]; pl = [round(x[2], 1) for x in r["line"]][-27:]
            st[s] = dict(now=r["now"], weeks=r["weeks"], stage=r["stage"], path=r["path"][-4:], wk="".join(AB[q] for _, q in r["wk"]),
                         line=ln, px=pl, si=r["since_imp"], sl=r["since_lead"], re=r["reentry"])
        rows[nm] = dict(index=ix, bench=bench_lab(nm), n=len(st), t=t26, wo=int(part), stocks=st)   # wo = dates after the last quadrant week
    return dict(asof=str(t[-1].date()), method=__doc__, rows=rows)


def main():
    from sector_weights import nse_members
    M, _mc, _u = nse_members()
    inv = {v: k for k, v in NAMES.items()}
    out = build("data/scan/", M, inv, NAMES, lambda nm: nm + " index")
    json.dump(out, open("data/scan/rotation_stocks.json", "w"), separators=(",", ":")); print("NSE", {k: v["n"] for k, v in out["rows"].items()})
    import world_sector_rrg as WS
    for mk, d, meta in (("US", "data/scan/us/", "data/universe/us_meta.csv"), ("ASX", "data/scan/asx/", "data/universe/asx_meta.csv")):
        if not os.path.exists(d + "stock_weekly.json"):
            continue
        nm = WS.CFG[mk]["names"]; m = pd.read_csv(meta)
        members = {nm[e]: set(m.loc[m.sector_index == e, "symbol"]) for e in nm}
        o = build(d, members, {v: k for k, v in nm.items()}, nm, lambda n, nm=nm: f"{n} ({ {v: k for k, v in nm.items()}[n]})")
        json.dump(o, open(d + "rotation_stocks.json", "w"), separators=(",", ":")); print(mk, {k: v["n"] for k, v in o["rows"].items()})


if __name__ == "__main__":
    main()
