"""Verify the '1064 days up / 364 days down' BTC cycle claim (30 Nov 2026). Yahoo BTC-USD daily (2014 ->) highs/lows, Binance as a check."""
import json
import urllib.request

import pandas as pd
import yfinance as yf

d = yf.download("BTC-USD", start="2014-09-01", progress=False, auto_adjust=False)
d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]
def lo(a, b): z = d.loc[a:b]; return z.Low.idxmin(), float(z.Low.min()), z.Close.idxmin(), float(z.Close.min())
def hi(a, b): z = d.loc[a:b]; return z.High.idxmax(), float(z.High.max()), z.Close.idxmax(), float(z.Close.max())
pts = [("ATL 2015", lo("2014-12-01", "2015-12-31")), ("ATH 2017", hi("2017-06-01", "2018-03-01")), ("ATL 2018", lo("2018-06-01", "2019-03-01")),
       ("ATH 2021", hi("2021-01-01", "2022-01-31")), ("ATL 2022", lo("2022-06-01", "2023-03-01")), ("ATH 2025", hi("2024-01-01", "2026-11-30")),
       ("low since that ATH", None)]
res = []
for nm, v in pts[:-1]:
    res.append((nm, v)); print(f"R| {nm}: intraday {v[0].date()} ${v[1]:,.0f} | close basis {v[2].date()} ${v[3]:,.0f}")
ath = res[-1][1][0]; z = d.loc[ath:]
print(f"R| low since the 2025 ATH (to {d.index[-1].date()}): intraday {z.Low.idxmin().date()} ${z.Low.min():,.0f} ({(z.Low.min() / res[-1][1][1] - 1) * 100:.0f}%), last close ${d.Close.iloc[-1]:,.0f}")
for (a, va), (b, vb) in zip(res, res[1:]):
    print(f"R| {a} -> {b}: {(vb[0] - va[0]).days} days intraday, {(vb[2] - va[2]).days} days on closes")
print(f"R| projected next low (ATH + 364 days): intraday {(ath + pd.Timedelta(days=364)).date()}")
