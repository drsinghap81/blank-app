"""10 Dec 2026 (Amritpal: "A simple sell on previous low break or a buy on high break works?" -> 1h / 4h version -> "Test it").
ETH and BTC (Binance USDT-M 5m resampled to 15m / 1h / 4h / 1d), Jan 2020 -> last full month, CoinDCX 0.075% a side (0.15% round trip),
1x, compounded, stops fill at the level (or the open on a gap); a bar that touches both levels is skipped (no entry) / counted as the
stop first. Rules (N = 1 is the previous candle; N = 2, 3 = the last 2 / 3 candles' high or low, to check neighbours):
  REV   : buy above the N-bar high, sell below the N-bar low, always reverse (stop-and-reverse).
  TRAIL : buy above the N-bar high, exit below the N-bar low (trailing each bar), then flat until the next break; shorts mirrored.
  LONG  : TRAIL longs only.
  +EMA  : TRAIL, longs only above the 200-bar EMA, shorts only below.
  RAND  : baseline - the TRAIL exit with a random side entered at a bar's open (30% of flat bars).
Choose on 2020-2023; 2024-26 and the last 12 months untouched. Buy-and-hold shown for reference."""
import os, runpy
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
COST = 0.0015


def run(d, N, mode):
    o, h, l, c = (d[k].values for k in "ohlc"); t = d.index
    hi = pd.Series(h).rolling(N).max().shift(1).values; lo = pd.Series(l).rolling(N).min().shift(1).values
    ema = pd.Series(c).ewm(span=200, adjust=False).mean().shift(1).values
    pos = 0; ent = 0.0; out = []; rng = np.random.default_rng(7)
    for i in range(201, len(c)):
        up, dn = h[i] >= hi[i], l[i] <= lo[i]
        if pos == 1 and dn:
            px = min(o[i], lo[i]); out.append((t[i], px / ent - 1 - COST)); pos = 0
            if mode == "REV":
                pos, ent = -1, px
                if up and o[i] > lo[i]:          # bar also hit the new short's stop after the reversal (no intrabar order known: assume it did)
                    out.append((t[i], px / hi[i] - 1 - COST)); pos = 0
            continue
        if pos == -1 and up:
            px = max(o[i], hi[i]); out.append((t[i], ent / px - 1 - COST)); pos = 0
            if mode == "REV":
                pos, ent = 1, px
                if dn and o[i] < hi[i]:
                    out.append((t[i], lo[i] / px - 1 - COST)); pos = 0
            continue
        if pos == 0 and mode == "RAND":       # baseline: same trailing exit, random side entered at the bar's open
            if rng.random() < 0.3:
                pos = 1 if rng.random() < 0.5 else -1; ent = o[i]
                if (pos == 1 and dn) or (pos == -1 and up):
                    out.append((t[i], (lo[i] / ent - 1 if pos == 1 else ent / hi[i] - 1) - COST)); pos = 0
            continue
        if pos == 0:
            okL = mode != "EMA" or c[i - 1] > ema[i]; okS = mode not in ("LONG",) and (mode != "EMA" or c[i - 1] < ema[i])
            if up and dn:
                # both levels touched in one bar: entered on the side nearer the open, then stopped at the other (the worst case)
                first = "L" if hi[i] - o[i] <= o[i] - lo[i] else "S"
                if first == "L" and okL:
                    e = max(o[i], hi[i]); out.append((t[i], lo[i] / e - 1 - COST))
                    if mode == "REV":
                        pos, ent = -1, lo[i]
                elif first == "S" and okS:
                    e = min(o[i], lo[i]); out.append((t[i], e / hi[i] - 1 - COST))
                    if mode == "REV":
                        pos, ent = 1, hi[i]
                continue
            if up and okL:
                pos, ent = 1, max(o[i], hi[i])
            elif dn and okS:
                pos, ent = -1, min(o[i], lo[i])
    return pd.DataFrame(out, columns=["t", "r"])


def stats(T, t0, t1):
    x = T[(T.t >= t0) & (T.t < t1)]
    yrs = max(1e-9, (t1 - t0).days / 365.25)
    if not len(x):
        return "no trades"
    eq = np.cumprod(1 + x.r.values); dd = (eq / np.maximum.accumulate(np.maximum(eq, 1)) - 1).min()
    return f"{eq[-1] ** (1 / yrs) * 100 - 100:+.1f}%/yr dd {dd * 100:.0f}% ({len(x) / yrs:.0f}/yr, avg {x.r.mean() * 100:+.2f}%)"


for sym in (("ETHUSDT",) if os.environ.get("PILOT") else ("ETHUSDT", "BTCUSDT")):
    d5 = M["load"](sym, (2024, 1) if os.environ.get("PILOT") else (2020, 1))
    end = d5.index[-1]; s = d5.index[0]
    T0, SPLIT, L12 = s, pd.Timestamp("2024-01-01"), end - pd.Timedelta(days=365)
    c0 = d5.c; print(f"R| {sym} {s.date()} -> {end.date()} | buy & hold 2020-23 {((c0[c0.index < SPLIT].iloc[-1] / c0.iloc[0]) ** (1 / max(1e-9, (SPLIT - s).days / 365.25)) - 1) * 100:+.0f}%/yr, "
          f"2024-26 {((c0.iloc[-1] / c0[c0.index >= SPLIT].iloc[0]) ** (365.25 / (end - SPLIT).days) - 1) * 100:+.0f}%/yr, last 12m {(c0.iloc[-1] / c0[c0.index >= L12].iloc[0] - 1) * 100:+.0f}%", flush=True)
    for tf in ("15min", "1h", "4h", "1D"):
        d = d5.resample(tf).agg(dict(o="first", h="max", l="min", c="last")).dropna()
        for mode in ("REV", "TRAIL", "LONG", "EMA", "RAND"):
            for N in (1, 2, 3):
                T = run(d, N, mode)
                by = T.groupby(T.t.dt.year).r.apply(lambda r: (np.prod(1 + r) - 1) * 100)
                print(f"R| {sym} {tf:5s} {mode:5s} N{N} | 2020-23 {stats(T, T0, SPLIT)} | 2024-26 {stats(T, SPLIT, end)} | last 12m {stats(T, L12, end)} | "
                      f"by year {', '.join(f'{y} {v:+.0f}%' for y, v in sorted(by.items(), reverse=True))}", flush=True)
