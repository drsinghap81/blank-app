"""Band-walk swing trade with a TRAILED exit instead of a fixed target (30 Nov 2026, Amritpal: "But it can also capture a big trade,
so test a version where target is trailed by some system").
Entry exactly as bb_walk_trade.py: fresh close outside BB(20, 2), band rising (buy) / falling (sell), both of the next 2 candles touch,
entry at the day-3 open. Initial stop = the signal candle's low (buy) / high (sell), intraday, always kept.
No target. Exit (whichever first), max 120 sessions:
  MID   a close back below the middle band (buy) / above it (sell) -> next open
  ST    Supertrend(10, 3) flips against the trade (close) -> next open
  CH    Chandelier: highest high since entry - 3 x ATR(22) (buy), intraday, only moves up (mirror for sells)
  E921  EMA9 crosses below EMA21 (buy) / above (sell) on the close -> next open
  FIX2  the old 1:2 target, for comparison
Reports per trade (R and %), win rate, average hold, share of trades >= 3R, the biggest trade, R a year (at 1% risk = % a year).
Costs: index 0.05%, crypto 0.15%, NSE stocks 0.2%. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crypto_systems as CS  # noqa: E402
import ema_band_ath as E  # noqa: E402

MAXH = 120
EXITS = ("MID", "ST", "CH", "E921", "FIX2")


def trades(o, h, l, c, D, val=None, minval=None, start=None):
    n = len(c)
    m = pd.Series(c).rolling(20).mean().to_numpy(); sd = pd.Series(c).rolling(20).std(ddof=0).to_numpy()
    up, lo = m + 2 * sd, m - 2 * sd
    pc = np.r_[c[0], c[:-1]]; tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    atr22 = pd.Series(tr).ewm(alpha=1 / 22, adjust=False).mean().to_numpy()
    red = CS.supertrend_red(h, l, c)
    e9 = pd.Series(c).ewm(span=9, adjust=False).mean().to_numpy(); e21 = pd.Series(c).ewm(span=21, adjust=False).mean().to_numpy()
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
            j = i + 3; e = o[j]; st0 = l[i] if side > 0 else h[i]; risk = (e - st0) * side
            if not risk > e * 0.001:
                continue
            for ex in EXITS:
                st = st0; ext = h[j] if side > 0 else l[j]; px = None; k = j
                tg = e + side * 2 * risk
                for k in range(j, min(n, j + MAXH)):
                    if (side > 0 and l[k] <= st) or (side < 0 and h[k] >= st):          # intraday stop (initial or chandelier)
                        px = (min(o[k], st) if side > 0 else max(o[k], st)) if k > j else st; break
                    if ex == "FIX2" and ((side > 0 and h[k] >= tg) or (side < 0 and l[k] <= tg)):
                        px = (max(o[k], tg) if side > 0 else min(o[k], tg)) if k > j else tg; break
                    if k + 1 >= n:
                        break
                    sig = False
                    if ex == "MID":
                        sig = c[k] < m[k] if side > 0 else c[k] > m[k]
                    elif ex == "ST":
                        sig = red[k] if side > 0 else not red[k]
                    elif ex == "E921":
                        sig = e9[k] < e21[k] if side > 0 else e9[k] > e21[k]
                    elif ex == "CH":
                        ext = max(ext, h[k]) if side > 0 else min(ext, l[k])
                        ch = ext - side * 3 * atr22[k]
                        st = max(st, ch) if side > 0 else min(st, ch)
                    if sig:
                        k += 1; px = o[k]; break
                if px is None:
                    px = c[k]
                out.append((D[j], side, ex, side * (px / e - 1), risk / e, k - j + 1))
    return pd.DataFrame(out, columns=["t", "side", "ex", "gross", "risk", "days"])


def report(name, T, cost, periods, yrs):
    print(f"R| ===== {name} (cost {cost * 100:.2f}%, {yrs:.1f} years)", flush=True)
    if not len(T):
        return
    T = T.copy(); T["net"] = T.gross - cost; T["Rn"] = T.net / T.risk
    for ex in EXITS:
        for sd, sl in ((0, "both"), (1, "buy"), (-1, "sell")):
            Z = T[(T.ex == ex) & ((T.side == sd) if sd else True)]
            if not len(Z):
                continue
            cells = []
            for a, b, lab in periods:
                X = Z[(Z.t >= a) & (Z.t < b)]
                cells.append(f"{lab}: n {len(X):5} won {(X.net > 0).mean() * 100 if len(X) else 0:3.0f}% {X.Rn.mean() if len(X) else 0:+.2f}R/tr")
            print(f"R|   {ex:4} {sl:4} | n {len(Z):5} won {(Z.net > 0).mean() * 100:3.0f}% {Z.Rn.mean():+.2f}R/tr {Z.net.mean() * 100:+.2f}%/tr "
                  f"hold {Z.days.mean():5.1f}d | >=3R {(Z.Rn >= 3).mean() * 100:3.0f}% best {Z.Rn.max():+5.1f}R | "
                  f"{Z.Rn.sum() / yrs:+5.1f}R/yr | " + " | ".join(cells), flush=True)


def yh(t, st):
    d = yf.download(t, start=st, progress=False, auto_adjust=False)
    d.columns = [x[0] if isinstance(x, tuple) else x for x in d.columns]
    return d[["Open", "High", "Low", "Close"]].dropna()


def main():
    far = pd.Timestamp("2100-01-01")
    for nm, t, st, cost in (("Bank Nifty", "^NSEBANK", "2007-01-01", 0.0005), ("Nifty", "^NSEI", "2007-01-01", 0.0005),
                            ("BTC", "BTC-USD", "2018-01-01", 0.0015), ("ETH", "ETH-USD", "2018-01-01", 0.0015)):
        d = yh(t, st)
        T = trades(*(d[k].to_numpy(float) for k in ("Open", "High", "Low", "Close")), d.index)
        if nm in ("BTC", "ETH"):
            P = [(pd.Timestamp("2023-01-01"), far, "2023-26"), (pd.Timestamp("2018-01-01"), pd.Timestamp("2023-01-01"), "2018-22")]
        else:
            P = [(pd.Timestamp("2023-01-01"), far, "2023-26"), (pd.Timestamp("2015-01-01"), pd.Timestamp("2023-01-01"), "2015-22"),
                 (pd.Timestamp("2007-01-01"), pd.Timestamp("2015-01-01"), "2007-14")]
        report(nm, T, cost, P, (d.index[-1] - d.index[22]).days / 365.25)
    if os.environ.get("PILOT"):
        return
    data = E.load(); rows = []
    for s, x in data.items():
        val = (x.C * x.V).rolling(20).mean().to_numpy()
        rows.append(trades(*(x[k].to_numpy(float) for k in "OHLC"), x.index, val, 1e8, pd.Timestamp("2008-01-01")))
    T = pd.concat(rows, ignore_index=True)
    P = [(pd.Timestamp("2023-01-01"), far, "2023-26"), (pd.Timestamp("2015-01-01"), pd.Timestamp("2023-01-01"), "2015-22"),
         (pd.Timestamp("2008-01-01"), pd.Timestamp("2015-01-01"), "2008-14")]
    report(f"NSE stocks ({len(data)} loaded, >= Rs 10 cr/day; R/yr = all stocks together)", T, 0.002, P, 18.9)


if __name__ == "__main__":
    main()
