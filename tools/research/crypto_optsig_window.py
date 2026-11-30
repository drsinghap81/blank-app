"""Option trader's signal on BTC / ETH, ONLY in the busy US-open hours (30 Nov 2026, Amritpal: "so what if you test option trader during
movement times only" - after crypto_hour_vol.py: 13:00-18:00 UTC moves 1.2-1.6x the average hour).
Signal (as the live option trader, rsi_vwap_tf.py): LONG when RSI(14) crosses above 60 with the close above the UTC-day VWAP; SHORT when RSI
crosses below 40 below VWAP. Entry = stop beyond the signal candle (3 bars); stop = other end of the signal candle; exit LIVE (half at 1R,
rest's stop to entry, rest out on a close beyond the 5-EMA) or RSI (out on the RSI crossing back).
WINDOW: only signal bars that close between 13:00 and 18:00 UTC (19:30-23:30 IST, midnight-5 am Melbourne); FLAT = also close any open
trade at the 19:00 UTC bar close (intraday). Compared with all hours. Bars: 5-minute, 15-minute, 1-hour (Binance, Jan 2020 -> now).
Costs per round trip: 0.15% (CoinDCX taker + slippage) and 0.05% (maker fills). Long + short and long only. Periods: whole, 2025-26,
last 12 months. Prints R| lines."""
import os
import sys
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rsi_vwap_tf as RV  # noqa: E402
import scalp_crypto as SC  # noqa: E402


def trades(x, exitm, both, window, flat):
    o, h, l, c, v = (x[k].to_numpy() for k in ("o", "h", "l", "c", "v")); n = len(c)
    idx = x.index; step = idx[1] - idx[0]
    hr_close = (idx + step).hour + (idx + step).minute / 60          # time the bar closes (UTC)
    okw = (hr_close > 13) & (hr_close <= 18) if window else np.ones(n, bool)
    flat_at = (hr_close >= 19) & (hr_close < 19 + step.total_seconds() / 3600) if flat else np.zeros(n, bool)
    key = idx.normalize(); tp = (h + l + c) / 3
    vw = (pd.Series(tp * v).groupby(key).cumsum() / pd.Series(v).groupby(key).cumsum().replace(0, np.nan)).to_numpy()
    em5 = pd.Series(c).ewm(span=5, adjust=False).mean().to_numpy(); r = RV.rsi(c)
    out = []; i = 30
    while i < n - 1:
        side = 0
        if okw[i]:
            if r[i - 1] <= 60 < r[i] and c[i] > vw[i]:
                side = 1
            elif both and r[i - 1] >= 40 > r[i] and c[i] < vw[i]:
                side = -1
        if not side:
            i += 1; continue
        trig, opp = (h[i], l[i]) if side > 0 else (l[i], h[i]); e = f = None
        for k in range(i + 1, min(n - 1, i + 3) + 1):
            hit = (side > 0 and h[k] > trig) or (side < 0 and l[k] < trig); brk = (side > 0 and l[k] < opp) or (side < 0 and h[k] > opp)
            if brk and not hit:
                break
            if hit:
                e = max(trig, o[k]) if side > 0 else min(trig, o[k]); f = k; break
        if e is None:
            i += 1; continue
        risk = abs(e - opp)
        if risk <= e * 0.0005:
            i += 1; continue
        sl = opp; half = None; px = None; xk = n - 1
        if (side > 0 and l[f] <= sl) or (side < 0 and h[f] >= sl):
            px, xk = sl, f
        else:
            for k in range(f + 1, n):
                st = e if (exitm == "LIVE" and half is not None) else sl
                if (side > 0 and l[k] <= st) or (side < 0 and h[k] >= st):
                    px = min(o[k], st) if side > 0 else max(o[k], st); xk = k; break
                if exitm == "LIVE":
                    if half is None and ((side > 0 and h[k] >= e + risk) or (side < 0 and l[k] <= e - risk)):
                        half = max(o[k], e + risk) if side > 0 else min(o[k], e - risk)
                    if (side > 0 and c[k] < em5[k]) or (side < 0 and c[k] > em5[k]):
                        px = c[k]; xk = k; break
                elif (side > 0 and r[k - 1] >= 40 > r[k]) or (side < 0 and r[k - 1] <= 60 < r[k]):
                    px = c[k]; xk = k; break
                if flat_at[k]:
                    px = c[k]; xk = k; break
            if px is None:
                px = c[-1]
        blend = (half + px) / 2 if half is not None else px
        g = side * (blend / e - 1)
        out.append(dict(t=idx[f], xt=idx[xk], side=side, g=g, risk=risk / e))
        i = xk + 1
    return pd.DataFrame(out)


def row(T, a, b, cost):
    Z = T[(T.xt >= a) & (T.xt < b)]
    if not len(Z):
        return "n 0"
    p = Z.g - cost; eq = (1 + p).cumprod(); yrs = max(0.25, (b - a).days / 365.25)
    cg = (eq.iloc[-1] ** (1 / yrs) - 1) * 100 if eq.iloc[-1] > 0 else -100
    return f"{cg:+6.1f}%/yr fall {(eq / eq.cummax() - 1).min() * 100:6.1f}% n {len(Z):4} won {(p > 0).mean() * 100:3.0f}% avg {(p / Z.risk).mean():+.2f}R"


def main():
    for sym in ("BTCUSDT", "ETHUSDT"):
        x5 = SC.load(sym, "5m", date(2020, 1, 1))
        frames = {"5-min": x5, "15-min": x5.resample("15min").agg({"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"}).dropna(),
                  "1-hour": x5.resample("1h").agg({"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"}).dropna()}
        end = x5.index[-1]; P = [(x5.index[0], "whole"), (pd.Timestamp("2025-01-01"), "2025-26"), (end - pd.DateOffset(years=1), "last 12m")]
        print(f"R| ===== {sym} {x5.index[0]:%Y-%m-%d} -> {end:%Y-%m-%d}", flush=True)
        for tf, x in frames.items():
            for window, flat, wl in ((False, False, "all hours      "), (True, False, "US window      "), (True, True, "US window, flat")):
                for ex in ("LIVE", "RSI"):
                    for both in (True, False):
                        T = trades(x, ex, both, window, flat)
                        if not len(T):
                            continue
                        for cost in (0.0015, 0.0005):
                            print(f"R| {tf:6} {wl} {ex:4} {'L+S' if both else 'L  '} cost {cost * 100:.2f}% | " +
                                  " | ".join(f"{lab}: {row(T, a, end, cost)}" for a, lab in P), flush=True)


if __name__ == "__main__":
    main()
