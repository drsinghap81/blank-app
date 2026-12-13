"""13 Dec 2026 (Amritpal: "Yes" to a 20-year test of factor-index rotation; claude/factor-index-rotation-test.md).
Downloads back-filled daily history from niftyindices.com (total return index, and P/E / P/B / dividend yield) for NSE's factor and
size indices, keeps the last trading day of each month, and prints R|M lines for local analysis (not committed)."""
import json, os, time
import pandas as pd, requests

IDX = ["NIFTY 50", "NIFTY NEXT 50", "NIFTY 500", "NIFTY MIDCAP 100", "NIFTY SMALLCAP 100", "NIFTY50 VALUE 20", "NIFTY500 VALUE 50",
       "NIFTY100 QUALITY 30", "NIFTY200 QUALITY 30", "NIFTY200 MOMENTUM 30", "NIFTY ALPHA 50", "NIFTY100 ALPHA 30", "NIFTY100 LOW VOLATILITY 30",
       "NIFTY LOW VOLATILITY 50", "NIFTY QUALITY LOW-VOLATILITY 30", "NIFTY ALPHA LOW-VOLATILITY 30", "NIFTY ALPHA QUALITY VALUE LOW-VOLATILITY 30",
       "NIFTY DIVIDEND OPPORTUNITIES 50", "NIFTY100 EQUAL WEIGHT", "NIFTY50 EQUAL WEIGHT", "NIFTY MIDCAP150 QUALITY 50", "NIFTY MIDCAP150 MOMENTUM 50",
       "NIFTY200 VALUE 30", "NIFTY500 MOMENTUM 50", "NIFTY GROWTH SECTORS 15", "NIFTY HIGH BETA 50"]
if os.environ.get("PILOT") == "1":
    IDX = IDX[:3]
S = requests.Session()
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
     "Content-Type": "application/json; charset=UTF-8", "Origin": "https://www.niftyindices.com",
     "Referer": "https://www.niftyindices.com/reports/historical-data", "X-Requested-With": "XMLHttpRequest"}
try:
    S.get("https://www.niftyindices.com/reports/historical-data", headers={"User-Agent": H["User-Agent"]}, timeout=30)
except Exception as e:  # noqa: BLE001
    print("R| warm-up failed", str(e)[:80])


def call(ep, name, a, b):
    cinfo = "{'name':'%s','startDate':'%s','endDate':'%s','indexName':'%s'}" % (name, a.strftime("%d-%b-%Y"), b.strftime("%d-%b-%Y"), name)
    for k in range(3):
        try:
            r = S.post(f"https://www.niftyindices.com/Backpage.aspx/{ep}", data=json.dumps({"cinfo": cinfo}), headers=H, timeout=40)
            if r.status_code == 200:
                d = r.json().get("d")
                return json.loads(d) if isinstance(d, str) else (d or [])
            if k == 2:
                print("R| http", ep, name, r.status_code)
        except Exception as e:  # noqa: BLE001
            if k == 2:
                print("R| err", ep, name, str(e)[:80])
        time.sleep(2)
    return []


for name in IDX:
    tri, pe = [], []
    for y in range(2005, pd.Timestamp.today().year + 1):
        a, b = pd.Timestamp(y, 1, 1), min(pd.Timestamp(y, 12, 31), pd.Timestamp.today())
        tri += call("getTotalReturnIndexString", name, a, b)
        pe += call("getpepbHistoricaldataDBtoString", name, a, b)
        time.sleep(0.4)
    if not tri:
        print("R| none", name); continue
    t = pd.DataFrame(tri); dc = next(c for c in t.columns if "date" in c.lower()); vc = next(c for c in t.columns if "return" in c.lower() or "tri" in c.lower())
    t = pd.Series(pd.to_numeric(t[vc].astype(str).str.replace(",", ""), errors="coerce").values, index=pd.to_datetime(t[dc], errors="coerce")).dropna().sort_index()
    p = pd.DataFrame(pe)
    if len(p):
        pdc = next(c for c in p.columns if "date" in c.lower()); p.index = pd.to_datetime(p[pdc], errors="coerce"); p = p.sort_index()
        cols = {k: next((c for c in p.columns if c.lower().startswith(k)), None) for k in ("pe", "pb", "div")}
    m = t.groupby(t.index.to_period("M")).tail(1)
    for d, v in m.items():
        row = [d.strftime("%Y-%m-%d"), name, f"{v}"]
        if len(p):
            q = p[p.index <= d].tail(1)
            row += [str(q[cols[k]].iloc[0]) if cols[k] and len(q) else "" for k in ("pe", "pb", "div")]
        print("R|M|" + "|".join(row))
    print(f"R| {name}: TRI {t.index[0].date()} -> {t.index[-1].date()} ({len(t)} days), P/E rows {len(p)}", flush=True)
