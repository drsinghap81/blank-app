"""5-stock baskets for the US, ASX and UK (3 Dec 2026, Amritpal: "I want to start of 5 stock basket that will be rebalanced monthly.
Apply for all markets" -> both options; engine in tools/basket5.py).
Universe = the app's Group Pulse lists (tools/group_pulse.py universe(): industry + sector per stock from data/universe/<mkt>_meta.csv),
same liquidity / price floors as Group Pulse. Yahoo daily, 12 years.
  A  per industry and per sector: the 5 strongest (6-month return), re-picked monthly; bought only when the basket line triggers
     Momentum / Cup 9/21 (variants ind-5str, sec-5str); paper book from 3 Dec 2026, 5 slots.
  B  the whole market's 5 strongest, always held, re-picked monthly.
Writes data/scan/<mkt>/baskets5.json + data/scan/<mkt>/sbasket_charts/. Paper / watch only."""
import json
import os
import sys
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import basket5 as B5  # noqa: E402
import group_pulse as GP  # noqa: E402
from session import drop_partial  # noqa: E402

START = pd.Timestamp("2026-12-03")
VARIANTS = [("ind-5str", "ind"), ("sec-5str", "sector"), ("x-ind", "x-ind"), ("x-sec", "x-sector")]


def download(tickers, period="12y"):
    out = {}

    def grab(ts):
        for a in range(0, len(ts), 150):
            ch = ts[a:a + 150]
            try:
                d = yf.download(ch, period=period, interval="1d", auto_adjust=True, progress=False, group_by="column", threads=True)
                for t in ch:
                    try:
                        x = pd.DataFrame({k: d[c][t] for k, c in (("c", "Close"), ("v", "Volume"), ("o", "Open"), ("h", "High"), ("l", "Low"))}).dropna(subset=["c"])
                        if len(x):
                            out[t] = x
                    except Exception:  # noqa: BLE001
                        pass
            except Exception as e:  # noqa: BLE001
                print("chunk failed", a, e, flush=True)
            time.sleep(3)
    grab(list(tickers))
    for wait in (60, 120):
        miss = [t for t in tickers if t not in out]
        if len(miss) < max(5, 0.02 * len(tickers)):
            break
        print(f"retry {len(miss)} after {wait}s", flush=True); time.sleep(wait); grab(miss)
    print("downloaded", len(out), "of", len(tickers), flush=True)
    return out


def run(mkt):
    cf = GP.CFG[mkt]; u = GP.universe(mkt)
    # only stocks Group Pulse lists today (liquid, priced above its floor)
    try:
        gp = json.load(open(cf["out"] + "group_pulse.json")); keep = {m["symbol"] for r in gp["rows"] for m in r["members"]}
    except Exception:  # noqa: BLE001
        keep = set(u.symbol)
    if mkt != "ASX":                                    # ASX Pulse keeps only ~100 stocks above A$10: baskets use the whole list, A$1+
        u = u[u.symbol.isin(keep)]
    tick = {s: (s.replace("/", "-").replace(".", "-") if mkt == "US" else s) + cf["suf"] for s in u.symbol}
    data = download(list(tick.values()) + [cf["bench"]])
    bench = data.get(cf["bench"]); bench = bench.c if bench is not None else None
    ok = {s: t for s, t in tick.items() if t in data and len(data[t]) > 160}
    C = pd.DataFrame({s: data[t].c for s, t in ok.items()}).sort_index()
    cnt = C.notna().sum(axis=1); C = C[cnt >= 0.5 * cnt.rolling(20, min_periods=1).max()]
    C = drop_partial(C, mkt)
    V, O, H, L = (pd.DataFrame({s: data[t][k] for s, t in ok.items()}).reindex(C.index) for k in ("v", "o", "h", "l"))
    mv, mp = (2e6, 1.0) if mkt == "ASX" else (cf["minval"], cf["minpx"])
    LQ = (((C * V).rolling(60, min_periods=40).median() >= mv) & (C >= mp)).fillna(False)
    grp = dict(zip(u.symbol, u.group)); sec = dict(zip(u.symbol, u.sector)); names = dict(zip(u.symbol, u.name))
    GS = {"ind": {}, "sector": {}}
    for s in C.columns:
        GS["ind"].setdefault(grp.get(s, "Other"), []).append(s); GS["sector"].setdefault(sec.get(s, "Other"), []).append(s)
    GS = {k: {g: v for g, v in d.items() if len(v) >= 6 and g not in ("Other", "nan")} for k, d in GS.items()}
    reg = {}
    if bench is not None:
        bb = bench.reindex(C.index).ffill(); reg = (bb > bb.rolling(200).mean()).to_dict()
    out = cf["out"]; cdir = os.path.join(out, "sbasket_charts"); logp = os.path.join(out, "baskets5_log.json")
    try:
        log = json.load(open(logp))
    except Exception:  # noqa: BLE001
        log = dict(start=str(START.date()), trades={})
    rows, hist, log, books = B5.build_a(C, O, H, L, LQ, GS, VARIANTS, reg, cdir, START, log, bench=bench)
    for r in rows:
        r["names"] = [names.get(m, m) for m in r["members"]]
    bk = B5.build_b(C, LQ, START, names, bench)
    json.dump(log, open(logp, "w"), separators=(",", ":"))
    res = dict(generated=datetime.now(timezone.utc).isoformat(timespec="seconds"), market=mkt, asof=str(C.index[-1].date()),
               variants=[v for v, _ in VARIANTS], rows=rows, history=hist[:300], books=books, paper=B5.paper_a(log, [v for v, _ in VARIANTS], START),
               market_basket=bk, groups={k: len(v) for k, v in GS.items()}, stocks=int(C.shape[1]),
               note="Today's listed stocks only (survivorship flatters the backtests). Paper / watch only.")
    json.dump(B5.clean(res), open(os.path.join(out, "baskets5.json"), "w"), separators=(",", ":"), allow_nan=False)
    n = {s: sum(1 for r in rows if r["state"] == s) for s in ("live", "wait", "none")}
    print(f"{mkt} {res['asof']}: {C.shape[1]} stocks, {len(rows)} baskets {n}; books " + "; ".join(f"{k} {b['cagr']}%/yr {b['worst']}% ({b['trades']})" for k, b in books.items()))
    if bk:
        print(f"  B: since 2010 {bk['since2010']} 2019+ {bk['since2019']} 2y {bk['last2y']} bench {bk['bench']} hold {[m['symbol'] for m in bk['members']]}")


if __name__ == "__main__":
    for m in (sys.argv[1:] or ["US", "ASX", "UK"]):
        try:
            run(m.upper())
        except Exception as ex:  # noqa: BLE001
            print(m, "failed", ex)
