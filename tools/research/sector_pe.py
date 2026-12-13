"""13 Dec 2026 (Amritpal: "do it for every sector, industry" - the P/E vs price / entry-point reading done for Nifty 50, 500, midcap,
smallcap). Downloads NSE ind_close_all for the last trading day of each month (Jan 2011 -> now) and prints every index's close, P/E,
P/B and dividend yield as R|D| lines for local analysis (not committed). NSE switched index P/E from standalone to consolidated
earnings on 31 Mar 2021, so the two eras are analysed separately."""
import io, os, time
from concurrent.futures import ThreadPoolExecutor
import pandas as pd, requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36", "Referer": "https://www.nseindia.com/"}


def get(d):
    for u in ("https://nsearchives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv",
              "https://archives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv"):
        for _ in range(2):
            try:
                r = requests.get(u.format(d=d), headers=UA, timeout=25)
                if r.status_code == 404:
                    break
                if r.status_code == 200 and b"Index" in r.content[:200]:
                    x = pd.read_csv(io.BytesIO(r.content)); x.columns = [c.strip() for c in x.columns]
                    return x
            except Exception:  # noqa: BLE001
                time.sleep(1)
    return None


def month_end(y, m):
    d = pd.Timestamp(y, m, 1) + pd.offsets.MonthEnd(0)
    for k in range(8):
        dd = d - pd.Timedelta(days=k)
        if dd.weekday() >= 5 or dd > pd.Timestamp.today():
            continue
        x = get(dd)
        if x is not None:
            return dd, x
    return None, None


months = [(y, m) for y in range(2011, pd.Timestamp.today().year + 1) for m in range(1, 13)
          if pd.Timestamp(y, m, 1) <= pd.Timestamp.today()]
if os.environ.get("PILOT") == "1":
    months = months[-3:]
with ThreadPoolExecutor(6) as ex:
    res = list(ex.map(lambda ym: month_end(*ym), months))
n = 0
for d, x in res:
    if x is None:
        continue
    col = lambda k: next((c for c in x.columns if k.lower() in c.lower()), None)  # noqa: E731
    nm, cl, pe, pb, dy = col("Index Name"), col("Clos"), col("P/E"), col("P/B"), col("Div")
    for _, r in x.iterrows():
        print(f"R|D|{d:%Y-%m-%d}|{str(r[nm]).strip().upper()}|{r[cl]}|{r[pe] if pe else ''}|{r[pb] if pb else ''}|{r[dy] if dy else ''}")
    n += 1
print("R| months", n, "of", len(months))
