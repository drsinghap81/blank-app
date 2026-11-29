"""BTC / ETH 4-hour: band-walk + Supertrend vs the LIVE Kalman 4-hour bot, one position at a time (30 Nov 2026, Amritpal: "Yes").
Data: Binance 4-hour spot candles 2020 -> now (same candles for both). Full capital per trade, 1x, 0.15% a round trip.
  KALMAN  as live (crypto_kb4: kalman_bands_test.sim, Q 0.02/0.001 R 200, bands 2.6 x MAE(100), stop low - 3 x ATR(100) trailing):
          BTC buy only, ETH buy and sell (an opposite signal closes and reverses) - also the other side setting for reference.
  BW      band walk: fresh 4-hour close above the upper band (20, 2), band rising, both next 2 candles touch -> buy at the 3rd candle's
          open; stop = signal candle's low; exit when Supertrend(10, 3) turns red on a close -> next open; one trade at a time.
  50/50   half the money in each (two separate books, no rebalancing).
  EITHER  one position per coin (CoinDCX allows one): when flat take whichever system's trade starts first; it exits by its own rule.
Equity marked at every 4-hour close (worst fall includes open-trade drawdowns). Periods: 2020-26, 2023-26, 2025-26, last 12 months.
Correlation of the two books' monthly returns. Prints R| lines."""
import os
import sys
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crypto_systems as CS  # noqa: E402
import kalman_bands_test as K  # noqa: E402
import scalp_crypto as SC  # noqa: E402

COST = 0.0015


def bw(o, h, l, c):
    n = len(c)
    m = pd.Series(c).rolling(20).mean().to_numpy(); sd = pd.Series(c).rolling(20).std(ddof=0).to_numpy(); up = m + 2 * sd
    red = CS.supertrend_red(h, l, c); out = []; busy = -1
    for i in range(22, n - 3):
        if i + 3 <= busy:
            continue
        if not (c[i] > up[i] and c[i - 1] <= up[i - 1] and up[i] > up[i - 1] and h[i + 1] >= up[i + 1] and h[i + 2] >= up[i + 2]):
            continue
        j = i + 3; e = o[j]; st = l[i]
        if not e - st > e * 0.001:
            continue
        px = None; k = j
        for k in range(j, n):
            if l[k] <= st:
                px = min(o[k], st) if k > j else st; break
            if k + 1 >= n:
                break
            if red[k]:
                k += 1; px = o[k]; break
        if px is None:
            px = c[k]
        out.append((j, k, 1, e, px)); busy = k
    return out


def kal(o, h, l, c, D, both):
    tr = K.sim(o, h, l, c, D, both, False, 0.0, D[220])
    ix = pd.Index(D); out = []
    for ed, side, ent, xd, ret, _ in tr:
        out.append((int(ix.get_loc(ed)), int(ix.get_loc(xd)), side, ent, ent * (1 + side * ret)))
    return out


def curve(trades, c):
    n = len(c); eq = np.ones(n); cur = 1.0; last = 0
    for (j, k, side, e, px) in sorted(trades):
        eq[last:j] = cur
        seg = cur * (1 + side * (c[j:k] / e - 1)); eq[j:k] = seg
        cur = cur * (1 + side * (px / e - 1) - COST); last = k
    eq[last:] = cur
    return eq


def either(A, B):
    allt = sorted([(t[0], 0, t) for t in A] + [(t[0], 1, t) for t in B]); out = []; busy = -1; src = [0, 0]
    for j, s, t in allt:
        if j < busy:
            continue
        out.append(t); busy = t[1]; src[s] += 1
    return out, src


def stats(eq, D, a, ntr):
    m = D >= a
    if m.sum() < 10:
        return "n/a"
    z = eq[m] / eq[m][0]; yrs = (D[-1] - D[m][0]).days / 365.25
    cg = (z[-1] ** (1 / yrs) - 1) * 100 if z[-1] > 0 else -100
    dd = (z / np.maximum.accumulate(z) - 1).min() * 100
    return f"{cg:+6.1f}%/yr fall {dd:6.1f}%" + (f" ({ntr(a)} tr)" if ntr else "")


def main():
    for sym, coin, liveboth in (("BTCUSDT", "BTC", False), ("ETHUSDT", "ETH", True)):
        x = SC.load(sym, "4h", date(2020, 1, 1)); x = x[(x.h >= x.l) & (x.l > 0)]
        o, h, l, c = (x[k].to_numpy(float) for k in "ohlc"); D = x.index
        s0 = D[220]
        P = [(s0, "2020-26"), (pd.Timestamp("2023-01-01"), "2023-26"), (pd.Timestamp("2025-01-01"), "2025-26"), (D[-1] - pd.DateOffset(years=1), "last 12m")]
        hold = (c / c[220]); hold[:220] = 1
        B = bw(o, h, l, c); Kl = kal(o, h, l, c, D, liveboth); Ko = kal(o, h, l, c, D, not liveboth)
        E2, src = either(Kl, B)
        eB, eK, eKo, eE = curve(B, c), curve(Kl, c), curve(Ko, c), curve(E2, c)
        books = [("HOLD " + coin, hold, None), (f"KALMAN live ({'buy+sell' if liveboth else 'buy only'})", eK, Kl),
                 (f"KALMAN ({'buy only' if liveboth else 'buy+sell'})", eKo, Ko), ("BAND WALK + Supertrend", eB, B)]
        print(f"R| ===== {coin} 4-hour, {D[0]:%Y-%m-%d} -> {D[-1]:%Y-%m-%d}, trades from {s0:%Y-%m-%d}", flush=True)
        for nm, eq, tr in books + [("50/50 Kalman live + band walk", None, None), (f"EITHER, one position (K {src[0]} / BW {src[1]})", eE, E2)]:
            cells = []
            for a, lab in P:
                if eq is None:
                    m = D >= a; zk = eK[m] / eK[m][0]; zb = eB[m] / eB[m][0]; z = 0.5 * zk + 0.5 * zb
                    yrs = (D[-1] - D[m][0]).days / 365.25; cg = (z[-1] ** (1 / yrs) - 1) * 100; dd = (z / np.maximum.accumulate(z) - 1).min() * 100
                    cells.append(f"{lab}: {cg:+6.1f}%/yr fall {dd:6.1f}%")
                else:
                    f = (lambda a, tr=tr: sum(1 for t in tr if D[t[0]] >= a)) if tr is not None else None
                    cells.append(f"{lab}: {stats(eq, D, a, f)}")
            extra = ""
            if tr:
                r = np.array([t[2] * (t[4] / t[3] - 1) - COST for t in tr])
                inpos = sum(t[1] - t[0] for t in tr) / (len(D) - 220) * 100
                extra = f" | won {(r > 0).mean() * 100:.0f}% avg {r.mean() * 100:+.2f}% in market {inpos:.0f}%"
            print(f"R|   {nm:38} | " + " | ".join(cells) + extra, flush=True)
        mk = pd.Series(eK, index=D).resample("ME").last().pct_change(); mb = pd.Series(eB, index=D).resample("ME").last().pct_change()
        print(f"R|   monthly return correlation Kalman vs band walk: {mk.corr(mb):.2f}", flush=True)
        if B and B[-1][1] >= len(D) - 1:
            j = B[-1][0]; print(f"R|   band walk OPEN now: bought {D[j]:%d %b %H:%M} at {B[-1][3]:.2f}, now {c[-1]:.2f}", flush=True)


if __name__ == "__main__":
    main()
