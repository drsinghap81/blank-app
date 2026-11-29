"""Bollinger band-walk swing trade, full history (30 Nov 2026, Amritpal: "Do you see worth testing it for a quick swing trade
strategy" - the 500-session Bank Nifty chart gave 17 trades, +0.15R a trade at 1:2).
Rules (the chart's rules exactly):
  Signal: a daily CLOSE above the upper band (20, 2) after a close inside it (fresh); the upper band is RISING on that candle
          (up[i] > up[i-1]). Mirror for a sell: close below the lower band, lower band falling.
  Confirm: BOTH of the next 2 candles touch the band (high >= that day's upper band / low <= lower band).
  Entry:  the open of day 3 (the candle after the 2nd touch).
  Stop:   A = the signal candle's low (buy) / high (sell)   <- the chart's rule
          B = the middle band at the 2nd touch candle
          C = 1.5 x ATR(14) from the entry
          (no trade if the entry gaps beyond the stop)
  Target: 2R and 3R. A candle touching both = stop first. Time exit: 20 sessions -> that close.
Costs per round trip: index 0.05%, crypto 0.15%, NSE stocks 0.2% (stocks >= Rs 10 cr/day at the signal).
Markets: Nifty, Bank Nifty (2007 ->), BTC, ETH (2018 ->), NSE stocks (2008 ->). Periods newest first. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ema_band_ath as E  # noqa: E402

MAXH = 20


def trades(o, h, l, c, D, val=None, minval=None, start=None):
    m = pd.Series(c).rolling(20).mean().to_numpy(); sd = pd.Series(c).rolling(20).std(ddof=0).to_numpy()
    up, lo = m + 2 * sd, m - 2 * sd; n = len(c)
    pc = np.r_[c[0], c[:-1]]; tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    atr = pd.Series(tr).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
    out = []
    for i in range(22, n - 3):
        if start is not None and D[i] < start:
            continue
        if val is not None and not val[i] >= minval:
            continue
        for side in (1, -1):
            if side > 0:
                ok = c[i] > up[i] and c[i - 1] <= up[i - 1] and up[i] > up[i - 1] and h[i + 1] >= up[i + 1] and h[i + 2] >= up[i + 2]
            else:
                ok = c[i] < lo[i] and c[i - 1] >= lo[i - 1] and lo[i] < lo[i - 1] and l[i + 1] <= lo[i + 1] and l[i + 2] <= lo[i + 2]
            if not ok:
                continue
            j = i + 3; e = o[j]
            stops = {"A": l[i] if side > 0 else h[i], "B": m[i + 2], "C": e - side * 1.5 * atr[i + 2]}
            for sk, st in stops.items():
                risk = (e - st) * side
                if not risk > e * 0.001:
                    continue
                for R in (2, 3):
                    tg = e + side * R * risk; px = None; k = j
                    for k in range(j, min(n, j + MAXH)):
                        if (side > 0 and l[k] <= st) or (side < 0 and h[k] >= st):
                            px = (min(o[k], st) if side > 0 else max(o[k], st)) if k > j else st; break
                        if (side > 0 and h[k] >= tg) or (side < 0 and l[k] <= tg):
                            px = (max(o[k], tg) if side > 0 else min(o[k], tg)) if k > j else tg; break
                    done = px is not None or j + MAXH <= n
                    if px is None:
                        k = min(n - 1, j + MAXH - 1); px = c[k]
                    out.append((D[j], side, sk, R, side * (px / e - 1), risk / e, k - j + 1, done))
    return pd.DataFrame(out, columns=["t", "side", "stop", "R", "gross", "risk", "days", "done"])


def report(name, T, cost, periods):
    print(f"R| ===== {name} (cost {cost * 100:.2f}%)", flush=True)
    if not len(T):
        print("R|   no trades", flush=True); return
    T = T.copy(); T["net"] = T.gross - cost; T["Rn"] = T.net / T.risk
    for sk, slab in (("A", "stop signal-candle low/high"), ("B", "stop middle band"), ("C", "stop 1.5xATR")):
        for R in (2, 3):
            for sd, sl in ((0, "both"), (1, "buy"), (-1, "sell")):
                Z = T[(T.stop == sk) & (T.R == R) & ((T.side == sd) if sd else True)]
                cells = []
                for a, b, lab in periods:
                    X = Z[(Z.t >= a) & (Z.t < b)]
                    if len(X):
                        cells.append(f"{lab}: n {len(X):4} won {(X.net > 0).mean() * 100:3.0f}% {X.Rn.mean():+.2f}R/tr {X.net.mean() * 100:+.2f}%/tr")
                    else:
                        cells.append(f"{lab}: n 0")
                if len(Z):
                    print(f"R|   {slab:27} 1:{R} {sl:4} | all n {len(Z):5} {Z.Rn.mean():+.2f}R {Z.net.mean() * 100:+.2f}%/tr "
                          f"hold {Z.days.mean():4.1f}d stop {Z.risk.median() * 100:.1f}% | " + " | ".join(cells), flush=True)


def yh(t, st):
    d = yf.download(t, start=st, progress=False, auto_adjust=False)
    d.columns = [x[0] if isinstance(x, tuple) else x for x in d.columns]
    return d[["Open", "High", "Low", "Close"]].dropna()


def main():
    P = lambda a: [(pd.Timestamp("2023-01-01"), pd.Timestamp("2100-01-01"), "2023-26"), (pd.Timestamp("2015-01-01"), pd.Timestamp("2023-01-01"), "2015-22"),
                   (pd.Timestamp(a), pd.Timestamp("2015-01-01"), f"{a[:4]}-14")]
    for nm, t, st, cost in (("Bank Nifty", "^NSEBANK", "2007-01-01", 0.0005), ("Nifty", "^NSEI", "2007-01-01", 0.0005),
                            ("BTC", "BTC-USD", "2018-01-01", 0.0015), ("ETH", "ETH-USD", "2018-01-01", 0.0015)):
        d = yh(t, st)
        T = trades(*(d[k].to_numpy(float) for k in ("Open", "High", "Low", "Close")), d.index)
        report(nm, T, cost, P(st if nm in ("BTC", "ETH") else "2007-01-01") if nm not in ("BTC", "ETH") else
               [(pd.Timestamp("2023-01-01"), pd.Timestamp("2100-01-01"), "2023-26"), (pd.Timestamp("2018-01-01"), pd.Timestamp("2023-01-01"), "2018-22")])
    if os.environ.get("PILOT"):
        return
    data = E.load(); rows = []
    for s, x in data.items():
        val = (x.C * x.V).rolling(20).mean().to_numpy()
        rows.append(trades(*(x[k].to_numpy(float) for k in "OHLC"), x.index, val, 1e8, pd.Timestamp("2008-01-01")))
    T = pd.concat(rows, ignore_index=True)
    report(f"NSE stocks ({len(data)} loaded, >= Rs 10 cr/day)", T, 0.002, P("2008-01-01"))


if __name__ == "__main__":
    main()
