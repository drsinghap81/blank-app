"""13 Dec 2026: probe whether niftyindices.com answers from GitHub Actions (for factor_hist.py)."""
import json, time, requests
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
     "Content-Type": "application/json; charset=UTF-8", "Origin": "https://www.niftyindices.com",
     "Referer": "https://www.niftyindices.com/reports/historical-data", "X-Requested-With": "XMLHttpRequest"}
S = requests.Session()
for u in ("https://www.niftyindices.com/", "https://www.niftyindices.com/reports/historical-data"):
    t = time.time()
    try:
        r = S.get(u, headers={"User-Agent": H["User-Agent"]}, timeout=15); print("R| GET", u, r.status_code, len(r.content), round(time.time() - t, 1))
    except Exception as e:  # noqa: BLE001
        print("R| GET fail", u, str(e)[:100], round(time.time() - t, 1))
cinfo = "{'name':'NIFTY 50','startDate':'01-Jan-2010','endDate':'31-Jan-2010','indexName':'NIFTY 50'}"
for ep in ("getTotalReturnIndexString", "getpepbHistoricaldataDBtoString", "getHistoricaldatatabletoString"):
    t = time.time()
    try:
        r = S.post(f"https://www.niftyindices.com/Backpage.aspx/{ep}", data=json.dumps({"cinfo": cinfo}), headers=H, timeout=15)
        print("R| POST", ep, r.status_code, r.text[:300].replace("\n", " "), round(time.time() - t, 1))
    except Exception as e:  # noqa: BLE001
        print("R| POST fail", ep, str(e)[:100], round(time.time() - t, 1))
