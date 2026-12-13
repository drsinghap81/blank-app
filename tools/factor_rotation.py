"""Factor index rotation, PAPER (13 Dec 2026, Amritpal: "We can go with 8 year basis"; research: claude/factor-index-rotation-test.md,
tools/research/factor_rotation.py).
Each month end, among 12 NSE factor / size indices, hold the one whose P/E relative to Nifty 50 is lowest against its own history
(at least 24 month ends, no hindsight; it also needs 12 months of returns). Two paper books:
  monthly : switch at every month end (backtest Jan 2019 - Nov 2026: 21.9%/yr, worst fall -22%; Nifty 500 14.9%, -29%)
  yearly  : switch only at the December month end (long-term tax; backtest 17.7%/yr, worst fall -35%)
Returns = price change + the published dividend yield / 12 (approximate total return). No costs or tax.
Data: data/scan/factor_hist.csv.gz (NSE ind_close_all month ends since Nov 2015; this script adds each new month end) and the latest
day's file for the live ranking. Output: data/scan/factor_rotation.json."""
import io
import json
import time

import numpy as np
import pandas as pd
import requests

HIST = "data/scan/factor_hist.csv.gz"; OUT = "data/scan/factor_rotation.json"
START = "2026-11-30"     # forward paper record: first pick made at this month end
BT_START = "2019-01-31"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36", "Referer": "https://www.nseindia.com/"}
NAMES = {"NIFTY 50": "Nifty 50", "NIFTY NEXT 50": "Nifty Next 50", "NIFTY MIDCAP 100": "Nifty Midcap 100", "NIFTY50 VALUE 20": "Nifty50 Value 20",
         "NIFTY500 VALUE 50": "Nifty500 Value 50", "NIFTY100 QUALITY 30": "Nifty100 Quality 30", "NIFTY100 LOW VOLATILITY 30": "Nifty100 Low Volatility 30",
         "NIFTY ALPHA 50": "Nifty Alpha 50", "NIFTY DIVIDEND OPPORTUNITIES 50": "Nifty Dividend Opportunities 50", "NIFTY100 EQUAL WEIGHT": "Nifty100 Equal Weight",
         "NIFTY ALPHA QUALITY VALUE LOW-VOLATILITY 30": "Nifty Alpha Quality Value Low-Volatility 30", "NIFTY200 MOMENTUM 30": "Nifty200 Momentum 30"}
BENCH = "NIFTY 500"
# 13 Dec 2026 (Amritpal: "Create provision for live"): the live book can only hold an index with a listed ETF, so it ranks these 6
# (symbols as used in tools/fund_scan.py). Backtest Jan 2019 - Nov 2026: monthly 19.3%/yr, worst fall -25.5%; yearly 16.6%, -35%
# (Nifty 500 14.9%, -29%); from Dec 2021 monthly 16.2% (Nifty 500 12.1%). The 12-index paper books stay as tested.
ETF = {"NIFTY NEXT 50": "JUNIORBEES", "NIFTY ALPHA 50": "ALPHA", "NIFTY100 LOW VOLATILITY 30": "LOWVOLIETF", "NIFTY50 VALUE 20": "NV20BEES",
       "NIFTY200 MOMENTUM 30": "MOMOMENTUM", "NIFTY MIDCAP 100": "MOM100"}
# sector indices kept too, for the cheap / fair / expensive tags (tools/valuation.py)
SECT = ["NIFTY AUTO", "NIFTY BANK", "NIFTY PRIVATE BANK", "NIFTY PSU BANK", "NIFTY FINANCIAL SERVICES", "NIFTY CAPITAL MARKETS", "NIFTY IT", "NIFTY FMCG",
        "NIFTY PHARMA", "NIFTY HEALTHCARE INDEX", "NIFTY METAL", "NIFTY ENERGY", "NIFTY OIL & GAS", "NIFTY REALTY", "NIFTY MEDIA", "NIFTY CONSUMER DURABLES",
        "NIFTY INDIA CONSUMPTION", "NIFTY INFRASTRUCTURE", "NIFTY COMMODITIES", "NIFTY CPSE", "NIFTY PSE", "NIFTY MNC", "NIFTY SERVICES SECTOR",
        "NIFTY INDIA MANUFACTURING", "NIFTY INDIA DEFENCE", "NIFTY CHEMICALS", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250"]
KEEP = list(NAMES) + [BENCH] + SECT


def nse_day(d):
    for u in ("https://nsearchives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv",
              "https://archives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv"):
        for _ in range(2):
            try:
                r = requests.get(u.format(d=d), headers=UA, timeout=25)
                if r.status_code == 404:
                    break
                if r.status_code == 200 and b"Index" in r.content[:200]:
                    x = pd.read_csv(io.BytesIO(r.content)); x.columns = [c.strip() for c in x.columns]
                    col = lambda k: next(c for c in x.columns if k.lower() in c.lower())  # noqa: E731
                    o = pd.DataFrame({"d": d.strftime("%Y-%m-%d"), "ix": x[col("Index Name")].astype(str).str.strip().str.upper(),
                                      "c": pd.to_numeric(x[col("Clos")], errors="coerce"), "pe": pd.to_numeric(x[col("P/E")], errors="coerce"),
                                      "dy": pd.to_numeric(x[col("Div")], errors="coerce")})
                    o.loc[o.ix == "NIFTY QUALITY 30", "ix"] = "NIFTY100 QUALITY 30"
                    return o[o.ix.isin(KEEP)]
            except Exception:  # noqa: BLE001
                time.sleep(1)
    return None


def last_file(day, back=8):
    for k in range(back):
        d = day - pd.Timedelta(days=k)
        if d.weekday() < 5:
            o = nse_day(d)
            if o is not None and len(o):
                return o
    return None


def update(H):
    today = pd.Timestamp.today().normalize()
    have = set(H.d)
    m = pd.Timestamp(H.d.max()) + pd.offsets.MonthEnd(1)
    while m < today:                       # every completed month end not yet stored
        o = last_file(m)
        if o is not None and o.d.iloc[0] not in have:
            H = pd.concat([H, o]); print("added month end", o.d.iloc[0])
        m += pd.offsets.MonthEnd(1)
    live = last_file(today, 6)             # the latest trading day, for the live ranking only (not stored)
    return H.sort_values(["d", "ix"]).reset_index(drop=True), live


def frames(H):
    C = H.pivot(index="d", columns="ix", values="c"); P = H.pivot(index="d", columns="ix", values="pe").where(lambda x: x > 0)
    Y = H.pivot(index="d", columns="ix", values="dy"); C.index = P.index = Y.index = pd.to_datetime(C.index)
    gap = (C.index.to_series().diff().dt.days / 30.4).round().fillna(1)
    R = C.pct_change() + (Y.shift(1) / 100 / 12).mul(gap, axis=0).fillna(0)
    RP = P.div(P["NIFTY 50"], axis=0)
    return C, P, Y, R, RP


def rank_at(i, R, RP, C, only=None):
    """the backtest's 'cheapest' rule at row i: percentile of today's relative P/E within this index's own history before today"""
    out = []
    for v in NAMES:
        if v == "NIFTY 50" or v not in R.columns or (only and v not in only):
            continue
        if i < 12 or R[v].iloc[i - 12:i + 1].isna().any():
            continue
        h = RP[v].iloc[:i + 1].dropna()
        if len(h) < 25 or pd.isna(RP[v].iloc[i]):
            continue
        out.append(dict(ix=v, pct=float((h.iloc[:-1] < h.iloc[-1]).mean())))
    return sorted(out, key=lambda r: r["pct"])


def book(R, RP, C, start, yearly, only=None):
    idx = R.index; ts = idx[idx >= start]; hold = None; rows = []
    for a, b in zip(ts[:-1], ts[1:]):
        i = idx.get_loc(a)
        if hold is None or not yearly or a.month == 12:
            rk = rank_at(i, R, RP, C, only)
            if rk:
                hold = rk[0]["ix"]
        r = R[hold].loc[b] if hold else np.nan
        rows.append(dict(d=b.strftime("%Y-%m-%d"), hold=hold, ret=None if pd.isna(r) else round(float(r) * 100, 2)))
    return rows


def summ(rows, bench):
    r = pd.Series([x["ret"] for x in rows], index=pd.to_datetime([x["d"] for x in rows]), dtype=float).dropna() / 100
    if r.empty:
        return None
    b = bench.reindex(r.index).fillna(0)
    eq, eb = (1 + r).cumprod(), (1 + b).cumprod(); yrs = max((r.index[-1] - r.index[0]).days / 365.25 + 1 / 12, 1 / 12)
    return dict(months=len(r), total=round((eq.iloc[-1] - 1) * 100, 1), cagr=round((eq.iloc[-1] ** (1 / yrs) - 1) * 100, 1),
                worst=round(float((eq / eq.cummax() - 1).min()) * 100, 1), bench_total=round((eb.iloc[-1] - 1) * 100, 1),
                bench_cagr=round((eb.iloc[-1] ** (1 / yrs) - 1) * 100, 1), bench_worst=round(float((eb / eb.cummax() - 1).min()) * 100, 1))


def main():
    H = pd.read_csv(HIST, dtype={"d": str})
    H, live = update(H)
    H.to_csv(HIST, index=False)
    C, P, Y, R, RP = frames(H)
    i = len(R) - 1; last = R.index[-1]
    rk = rank_at(i, R, RP, C)
    lev = (1 + R.fillna(0)).cumprod()
    table = []
    for v in NAMES:
        if v not in C.columns:
            continue
        p = P[v].iloc[-1]; d = dict(ix=v, name=NAMES[v], pe=None if pd.isna(p) else round(float(p), 2),
                                    rel=None if pd.isna(RP[v].iloc[-1]) else round(float(RP[v].iloc[-1]), 3),
                                    dy=None if pd.isna(Y[v].iloc[-1]) else round(float(Y[v].iloc[-1]), 2),
                                    r12=None if pd.isna(lev[v].iloc[i - 12]) else round(float((lev[v].iloc[i] / lev[v].iloc[i - 12] - 1) * 100), 1))
        m = next((r for r in rk if r["ix"] == v), None); d["pct"] = None if m is None else round(m["pct"] * 100)
        if live is not None:
            lv = live.set_index("ix"); n50 = lv.pe.get("NIFTY 50")
            if v in lv.index and n50 and lv.pe.get(v) and v != "NIFTY 50":
                h = RP[v].dropna(); d["pct_live"] = round(float((h < lv.pe[v] / n50).mean()) * 100); d["pe_live"] = round(float(lv.pe[v]), 2)
        table.append(d)
    table.sort(key=lambda d: (d["pct"] is None, d["pct"] if d["pct"] is not None else 999))
    bench = R[BENCH]
    bt_m, bt_y = book(R, RP, C, BT_START, False), book(R, RP, C, BT_START, True)
    fw_m, fw_y = book(R, RP, C, START, False), book(R, RP, C, START, True)
    bt_l, fw_l = book(R, RP, C, BT_START, False, ETF), book(R, RP, C, START, False, ETF)
    rkl = rank_at(i, R, RP, C, ETF); pick_l = rkl[0]["ix"] if rkl else None
    pick_m = rk[0]["ix"] if rk else None
    pick_y = fw_y[-1]["hold"] if fw_y else pick_m          # the yearly book keeps its December pick
    if last.month == 12 or not fw_y:
        pick_y = pick_m
    live_pick = None
    if live is not None:
        L = [d for d in table if d.get("pct_live") is not None and d["ix"] != "NIFTY 50" and d["pct"] is not None]
        live_pick = min(L, key=lambda d: d["pct_live"])["ix"] if L else None
    out = dict(asof=last.strftime("%Y-%m-%d"), live_asof=None if live is None else live.d.iloc[0],
               rule="Hold the index whose P/E relative to Nifty 50 is lowest against its own history (month-end check).",
               monthly=dict(pick=pick_m, name=NAMES.get(pick_m), next_check=(last + pd.offsets.MonthEnd(1)).strftime("%Y-%m-%d"),
                            forward=fw_m, fwd=summ(fw_m, bench), backtest=summ(bt_m, bench)),
               yearly=dict(pick=pick_y, name=NAMES.get(pick_y), next_check=f"{last.year if last.month < 12 else last.year + 1}-12-31",
                           forward=fw_y, fwd=summ(fw_y, bench), backtest=summ(bt_y, bench)),
               live=dict(pick=pick_l, name=NAMES.get(pick_l), etf=ETF.get(pick_l), close=None if pick_l is None else round(float(C[pick_l].iloc[-1]), 2),
                         decided=last.strftime("%Y-%m-%d"), prev=fw_l[-1]["hold"] if fw_l else None, prev_etf=ETF.get(fw_l[-1]["hold"]) if fw_l else None,
                         next_check=(last + pd.offsets.MonthEnd(1)).strftime("%Y-%m-%d"), forward=fw_l, fwd=summ(fw_l, bench), backtest=summ(bt_l, bench),
                         etfs=ETF),
               live_pick=live_pick, live_name=NAMES.get(live_pick), table=table, start=START)
    json.dump(out, open(OUT, "w"), indent=1)
    print("factor rotation:", out["asof"], "monthly pick", out["monthly"]["name"], "| yearly", out["yearly"]["name"], "| live", out["live_name"],
          "| backtest", out["monthly"]["backtest"])


if __name__ == "__main__":
    main()
