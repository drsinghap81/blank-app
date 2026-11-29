"""Band-walk trade on SHORT-TERM charts (30 Nov 2026, Amritpal: "Check on short term charts also").
Same rules as bb_walk_trail.py (fresh close outside BB(20, 2), band rising / falling, both next 2 candles touch, entry at the 3rd candle's
open, stop = signal candle's low / high; exits MID / ST (Supertrend 10, 3) / CH / E921 / FIX2 (1:2); max 120 candles), on:
  Nifty, Bank Nifty, Nifty 50 stocks: Yahoo 60-minute (last ~2 years) and 15-minute (last 60 days)
  BTC, ETH: Binance 15-minute, 1-hour, 4-hour (2020 ->)
Costs a round trip: index 0.05%, stocks 0.1%, crypto 0.15%. Prints R| lines."""
import os
import sys
from datetime import date

import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bb_walk_trail as BT  # noqa: E402
import scalp_crypto as SC  # noqa: E402

N50 = ("RELIANCE HDFCBANK ICICIBANK INFY TCS BHARTIARTL ITC LT SBIN AXISBANK KOTAKBANK HINDUNILVR BAJFINANCE M&M SUNPHARMA MARUTI "
       "HCLTECH NTPC TATAMOTORS ULTRACEMCO TITAN POWERGRID ONGC ADANIENT ADANIPORTS ASIANPAINT BAJAJFINSV COALINDIA JSWSTEEL TATASTEEL "
       "NESTLEIND WIPRO GRASIM TECHM HINDALCO DRREDDY CIPLA SBILIFE HDFCLIFE BRITANNIA EICHERMOT APOLLOHOSP INDUSINDBK TRENT BEL "
       "BAJAJ-AUTO HEROMOTOCO SHRIRAMFIN TATACONSUM BPCL").split()


def run(o, h, l, c, D):
    return BT.trades(o, h, l, c, D)


def yarr(d):
    d = d.dropna(); d = d[(d.High >= d.Low) & (d.Close > 0)]
    return d.Open.to_numpy(float), d.High.to_numpy(float), d.Low.to_numpy(float), d.Close.to_numpy(float), d.index.tz_localize(None) if d.index.tz else d.index


def main():
    end = pd.Timestamp.utcnow().tz_localize(None)
    for iv, per in (("60m", "729d"), ("15m", "59d")):
        a12 = end - pd.DateOffset(months=12)
        P = [(a12, pd.Timestamp("2100-01-01"), "last 12m"), (pd.Timestamp("2000-01-01"), a12, "before")] if iv == "60m" else \
            [(pd.Timestamp("2000-01-01"), pd.Timestamp("2100-01-01"), "all")]
        for nm, t in (("Nifty", "^NSEI"), ("Bank Nifty", "^NSEBANK")):
            d = yf.download(t, period=per, interval=iv, progress=False, auto_adjust=False)
            d.columns = [x[0] if isinstance(x, tuple) else x for x in d.columns]
            o, h, l, c, D = yarr(d[["Open", "High", "Low", "Close"]])
            BT.report(f"{nm} {iv} ({len(c)} candles)", run(o, h, l, c, D), 0.0005, P, max(0.1, (D[-1] - D[0]).days / 365.25))
        tk = [s + ".NS" for s in N50]
        d = yf.download(tk, period=per, interval=iv, progress=False, auto_adjust=False, group_by="column", threads=True)
        rows = []; yrs = 0.1
        for t in tk:
            try:
                x = pd.DataFrame({"Open": d["Open"][t], "High": d["High"][t], "Low": d["Low"][t], "Close": d["Close"][t]})
            except Exception:  # noqa: BLE001
                continue
            if x.dropna().shape[0] < 200:
                continue
            o, h, l, c, D = yarr(x)
            rows.append(run(o, h, l, c, D)); yrs = max(yrs, (D[-1] - D[0]).days / 365.25)
        if rows:
            BT.report(f"Nifty 50 stocks {iv} ({len(rows)} stocks)", pd.concat(rows, ignore_index=True), 0.001, P, yrs)
    P = [(pd.Timestamp("2023-01-01"), pd.Timestamp("2100-01-01"), "2023-26"), (pd.Timestamp("2020-01-01"), pd.Timestamp("2023-01-01"), "2020-22")]
    for sym in ("BTCUSDT", "ETHUSDT"):
        for tf in ("4h", "1h", "15m"):
            x = SC.load(sym, tf, date(2020, 1, 1))
            o, h, l, c = (x[k].to_numpy(float) for k in "ohlc")
            BT.report(f"{sym} {tf} ({len(c)} candles)", run(o, h, l, c, x.index), 0.0015, P, (x.index[-1] - x.index[0]).days / 365.25)


if __name__ == "__main__":
    main()
