"""Cheap / fair / expensive tag for stocks and ETFs (13 Dec 2026, Amritpal: "mark current holdings as cheap fair overvalued based on
this"). Based on claude/sector-pe-vs-history.md: since Apr 2021, sector indices in the cheapest fifth of their own P/E history were
up a year later 83% of the time (median +14%) vs 60% (+3.6%) for the dearest fifth; before 2021 there was no such pattern. Not
tested at stock level - a label, not a sell or buy signal.
  sector tag : the stock's NSE sector index P/E vs its own history since Apr 2021 (consolidated earnings): < 33% cheap, > 67% expensive
  stock nudge: stock P/E (Yahoo, data/scan/fundamentals.json) under 0.7x its sector's -> one step cheaper; over 1.5x -> one step dearer
  ETF       : its index's P/E vs own history
Sources: data/scan/factor_hist.csv.gz (NSE month ends, kept by tools/factor_rotation.py), data/universe/nifty500.csv (NSE industry),
data/universe/nse_industry.csv (Yahoo sector for the rest). Output: data/scan/valuation.json (public market data only)."""
import json

import pandas as pd

OUT = "data/scan/valuation.json"
IND = {"Information Technology": "NIFTY IT", "Fast Moving Consumer Goods": "NIFTY FMCG", "Automobile and Auto Components": "NIFTY AUTO",
       "Metals & Mining": "NIFTY METAL", "Power": "NIFTY ENERGY", "Oil Gas & Consumable Fuels": "NIFTY OIL & GAS", "Realty": "NIFTY REALTY",
       "Consumer Durables": "NIFTY CONSUMER DURABLES", "Services": "NIFTY SERVICES SECTOR", "Construction": "NIFTY INFRASTRUCTURE",
       "Telecommunication": "NIFTY INFRASTRUCTURE", "Construction Materials": "NIFTY COMMODITIES", "Consumer Services": "NIFTY INDIA CONSUMPTION",
       "Capital Goods": "NIFTY INDIA MANUFACTURING", "Chemicals": "NIFTY CHEMICALS", "Media Entertainment & Publication": "NIFTY MEDIA",
       "Healthcare": "NIFTY HEALTHCARE INDEX", "Financial Services": "NIFTY FINANCIAL SERVICES"}
YSEC = {"Financial Services": "NIFTY FINANCIAL SERVICES", "Technology": "NIFTY IT", "Healthcare": "NIFTY HEALTHCARE INDEX",
        "Consumer Defensive": "NIFTY FMCG", "Consumer Cyclical": "NIFTY INDIA CONSUMPTION", "Basic Materials": "NIFTY COMMODITIES",
        "Industrials": "NIFTY INDIA MANUFACTURING", "Energy": "NIFTY OIL & GAS", "Utilities": "NIFTY ENERGY", "Real Estate": "NIFTY REALTY",
        "Communication Services": "NIFTY SERVICES SECTOR"}
ETF = {"NIFTYBEES": "NIFTY 50", "SETFNIF50": "NIFTY 50", "JUNIORBEES": "NIFTY NEXT 50", "MID150BEES": "NIFTY MIDCAP 150", "MIDCAPETF": "NIFTY MIDCAP 150",
       "SMALLCAP": "NIFTY SMALLCAP 250", "BANKBEES": "NIFTY BANK", "PSUBNKBEES": "NIFTY PSU BANK", "ITBEES": "NIFTY IT", "PHARMABEES": "NIFTY PHARMA",
       "HEALTHIETF": "NIFTY HEALTHCARE INDEX", "AUTOBEES": "NIFTY AUTO", "INFRABEES": "NIFTY INFRASTRUCTURE", "CONSUMBEES": "NIFTY INDIA CONSUMPTION",
       "CPSEETF": "NIFTY CPSE", "MODEFENCE": "NIFTY INDIA DEFENCE", "MOM100": "NIFTY MIDCAP 100", "MOMOMENTUM": "NIFTY200 MOMENTUM 30",
       "ALPHA": "NIFTY ALPHA 50", "LOWVOLIETF": "NIFTY100 LOW VOLATILITY 30", "NV20BEES": "NIFTY50 VALUE 20"}
STEPS = ["cheap", "fair", "expensive"]


def main():
    H = pd.read_csv("data/scan/factor_hist.csv.gz", dtype={"d": str})
    H = H[(H.d >= "2021-04-01") & (H.pe > 0)]
    sec = {}
    for ix, g in H.groupby("ix"):
        g = g.sort_values("d")
        if len(g) < 24:
            continue
        now = float(g.pe.iloc[-1]); pct = float((g.pe.iloc[:-1] < now).mean()) * 100
        sec[ix] = dict(pe=round(now, 1), med=round(float(g.pe.median()), 1), pct=round(pct), months=len(g),
                       tag="cheap" if pct < 33 else "expensive" if pct > 67 else "fair")
    F = json.load(open("data/scan/fundamentals.json")).get("s", {})
    n5 = pd.read_csv("data/universe/nifty500.csv"); ind = dict(zip(n5.Symbol, n5.Industry))
    try:
        Y = pd.read_csv("data/universe/nse_industry.csv"); ysec = dict(zip(Y.symbol, Y.sector)); ybas = dict(zip(Y.symbol, Y.basic_industry))
    except Exception:  # noqa: BLE001
        ysec, ybas = {}, {}
    try:
        DEF = set(pd.read_csv("data/universe/themes/indiadefence.csv").Symbol)
    except Exception:  # noqa: BLE001
        DEF = set()
    out = {}
    for s, f in F.items():
        i = ind.get(s); ix = IND.get(i) if i else YSEC.get(ysec.get(s))
        b = str(ybas.get(s) or "")
        if i == "Financial Services" or ysec.get(s) == "Financial Services":
            ix = "NIFTY PRIVATE BANK" if "Banks - Regional" in b and s not in ("SBIN", "BANKBARODA", "PNB", "CANBK", "UNIONBANK", "BANKINDIA", "INDIANB",
                                                                                 "IOB", "UCOBANK", "CENTRALBK", "MAHABANK", "PSB") else \
                 "NIFTY PSU BANK" if "Banks - Regional" in b else "NIFTY FINANCIAL SERVICES"
        if i == "Healthcare" and "Drug" in b:
            ix = "NIFTY PHARMA"
        if s in DEF:
            ix = "NIFTY INDIA DEFENCE"
        S = sec.get(ix)
        if not S:
            continue
        pe = f.get("pe")
        if not pe or pe <= 0:
            out[s] = dict(ix=ix, sec=S["tag"], spct=S["pct"], spe=S["pe"], tag="no earnings", why="no positive P/E (loss or no data)"); continue
        k = STEPS.index(S["tag"]); r = pe / S["pe"] if S["pe"] else 1
        if r < 0.7:
            k = max(0, k - 1)
        elif r > 1.5:
            k = min(2, k + 1)
        out[s] = dict(ix=ix, pe=round(pe, 1), spe=S["pe"], spct=S["pct"], sec=S["tag"], tag=STEPS[k],
                      why=f"sector {S['tag']} ({S['pct']}% of its own P/E history); stock P/E {pe:.0f} vs sector {S['pe']:.0f}")
    for e, ix in ETF.items():
        S = sec.get(ix)
        if S:
            out[e] = dict(ix=ix, etf=True, spe=S["pe"], spct=S["pct"], sec=S["tag"], tag=S["tag"], why=f"index P/E {S['pe']:.1f} at {S['pct']}% of its own history")
    json.dump(dict(asof=H.d.max(), rule=__doc__.split("\n")[0], sectors=sec, s=out), open(OUT, "w"))
    print("valuation:", H.d.max(), len(out), "symbols;", {t: sum(1 for v in out.values() if v["tag"] == t) for t in STEPS + ["no earnings"]})


if __name__ == "__main__":
    main()
