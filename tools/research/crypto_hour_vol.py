"""When do BTC / ETH move most in a day? (30 Nov 2026, Amritpal: "when btc and eth moves most during 24 hours, which slots").
Binance 1-hour spot candles (data.binance.vision), last 12 months and 2024-26. Per UTC hour: average range (high-low)/open %,
average |close-open| %, share of the day's range; plus by weekday. Hours shown in UTC, IST and Melbourne (AEDT, UTC+11). Prints R| lines."""
import os
import sys
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scalp_crypto as SC  # noqa: E402


def main():
    for sym in ("BTCUSDT", "ETHUSDT"):
        x = SC.load(sym, "1h", date(2024, 1, 1))
        x["rng"] = (x.h - x.l) / x.o * 100; x["mv"] = (x.c - x.o).abs() / x.o * 100
        end = x.index[-1]
        for lab, a in (("last 12 months", end - pd.DateOffset(years=1)), ("2024-26", x.index[0])):
            z = x[x.index >= a]; g = z.groupby(z.index.hour)
            r = g.rng.mean(); m = g.mv.mean(); avg = r.mean()
            print(f"R| ===== {sym} {lab}: average 1-hour range {avg:.2f}%", flush=True)
            for h in r.sort_values(ascending=False).index:
                ist = (h * 60 + 330) % 1440; mel = (h + 11) % 24
                print(f"R|   UTC {h:02d}:00 | IST {ist // 60:02d}:{ist % 60:02d} | Melbourne {mel:02d}:00 | range {r[h]:.2f}% ({r[h] / avg * 100:3.0f}% of avg) | move {m[h]:.2f}%", flush=True)
            wd = z.groupby(z.index.dayofweek).rng.mean()
            print("R|   by weekday (UTC): " + " ".join(f"{['Mon','Tue','Wed','Thu','Fri','Sat','Sun'][d]} {v:.2f}%" for d, v in wd.items()), flush=True)


if __name__ == "__main__":
    main()
