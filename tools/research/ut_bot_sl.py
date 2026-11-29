"""UT Bot with a stop at the signal candle (29 Nov 2026, Amritpal: "If we put a SL above candle high for short and below buy candle low for buy").
Signal at the bar's close -> entry at the next open. Stop = the SIGNAL candle's low (long) / high (short), live from entry: hit when a later
bar (or the entry bar after its open) trades through it; fill at the stop, or at the open if the bar gaps through. An opposite UT signal
still exits (and reverses in "both"). After a stop-out: flat until the next signal. If the entry opens already beyond the stop
(gap through the signal candle), the trade is skipped.
Same grid / split / costs as ut_bot_tune.py (PICK to 31 Dec 2024, TEST 2025 -> now), modes buy / sell / both, daily and 4-hour.
Also shows each setting WITHOUT the stop for comparison. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ut_bot_crypto as u  # noqa: E402
import ut_bot_tune as t  # noqa: E402


def run(df, sig, mode):
    o, h, l, c = (df[k].to_numpy(float) for k in ("Open", "High", "Low", "Close")); idx = df.index; n = len(c)
    pos, ent, stp = 0, 0.0, 0.0; rets = []; nstop = 0
    for i in range(50, n):
        if pos:                                    # stop check on this bar (entry happened at this bar's open or earlier)
            if pos > 0 and l[i] <= stp:
                px = min(o[i], stp); rets.append((idx[i], px / ent - 1 - 2 * u.SIDE_COST)); pos = 0; nstop += 1
            elif pos < 0 and h[i] >= stp:
                px = max(o[i], stp); rets.append((idx[i], -(px / ent - 1) - 2 * u.SIDE_COST)); pos = 0; nstop += 1
        s = sig[i]
        if not s or i + 1 >= n:
            continue
        want = s if mode == "both" else ((1 if s > 0 else 0) if mode == "buy" else (-1 if s < 0 else 0))
        px = o[i + 1]
        if pos and want != pos:
            rets.append((idx[i + 1], pos * (px / ent - 1) - 2 * u.SIDE_COST)); pos = 0
        if want and want != pos:
            st = l[i] if want > 0 else h[i]
            if (want > 0 and px <= st) or (want < 0 and px >= st):
                continue
            pos, ent, stp = want, px, st
            # the entry bar itself: the stop can be hit after the open
            j = i + 1
            if (pos > 0 and l[j] <= stp) or (pos < 0 and h[j] >= stp):
                rets.append((idx[j], pos * (stp / ent - 1) - 2 * u.SIDE_COST)); pos = 0; nstop += 1
    if pos:
        rets.append((idx[-1], pos * (c[-1] / ent - 1)))
    return rets, nstop


def main():
    data = {}
    for coin, pair in u.ct.PAIRS.items():
        d1 = u.fetch(pair, "1D", u.NOW - 2000 * 86400, 400)
        h1 = u.fetch(pair, "60", int(d1.index[0].timestamp()), 20)
        data[coin] = {"daily": d1, "4-hour": u.group(h1, "4h")}
    for tf in ("daily", "4-hour"):
        res = {}; dist = {}
        for coin in data:
            df = data[coin][tf]; df = df[(df.High >= df.Low) & (df.Low > 0)]
            a = df.index[50]; end = df.index[-1] + pd.Timedelta(days=1)
            print(f"R| ===== {coin} {tf}: PICK {a:%Y-%m-%d} -> 2024-12-31, TEST 2025 -> {df.index[-1]:%Y-%m-%d}", flush=True)
            rng = ((df.High - df.Low) / df.Close * 100)
            dist[coin] = rng.median()
            for k in t.KEYS:
                for p in t.PERS:
                    sig = u.ut(df, k, p)
                    for mode in ("buy", "sell", "both"):
                        R, ns = run(df, sig, mode); R0 = t.run(df, sig, mode)
                        res[(coin, k, p, mode)] = (t.st(R, a, t.SPLIT), t.st(R, t.SPLIT, end), t.st(R, a, end), ns, t.st(R0, t.SPLIT, end), t.st(R0, a, end))
            print(f"R|   {coin} median candle range {dist[coin]:.1f}% (about the stop distance)", flush=True)
        for mode in ("buy", "sell", "both"):
            print(f"R| --- {tf} {mode.upper()} with candle stop", flush=True)
            for coin in data:
                rows = sorted(((v[0]["score"], k, p, v) for (c, k, p, m), v in res.items() if c == coin and m == mode), key=lambda z: -z[0])
                for sc, k, p, (tr, te, al, ns, te0, al0) in rows[:2]:
                    print(f"R|   {coin} best-on-pick key {k} ATR {p:<2}: PICK {tr['cagr']:+6.1f}%/yr fall {tr['dd']:6.1f}% ({tr['n']}) -> TEST {te['tot']:+6.1f}% fall {te['dd']:6.1f}% "
                          f"(no stop: TEST {te0['tot']:+6.1f}%)", flush=True)
                V = [v for (c, k, p, m), v in res.items() if c == coin and m == mode]
                print(f"R|   {coin} all 90: TEST median {np.median([v[1]['tot'] for v in V]):+.1f}% ({np.mean([v[1]['tot'] > 0 for v in V]) * 100:.0f}% positive) | "
                      f"without stop {np.median([v[4]['tot'] for v in V]):+.1f}% ({np.mean([v[4]['tot'] > 0 for v in V]) * 100:.0f}% positive); "
                      f"WHOLE period median {np.median([v[2]['cagr'] for v in V]):+.1f}%/yr vs {np.median([v[5]['cagr'] for v in V]):+.1f}%/yr without; "
                      f"stop better in {np.mean([v[2]['cagr'] > v[5]['cagr'] for v in V]) * 100:.0f}% of settings", flush=True)
            for k, p in ((2, 1), (4.5, 7)):
                s = "  ".join(f"{c}: WHOLE {res[(c, k, p, mode)][2]['cagr']:+.1f}%/yr fall {res[(c, k, p, mode)][2]['dd']:.0f}% ({res[(c, k, p, mode)][2]['n']} trades, {res[(c, k, p, mode)][3]} stopped), "
                              f"TEST {res[(c, k, p, mode)][1]['tot']:+.1f}% | no stop WHOLE {res[(c, k, p, mode)][5]['cagr']:+.1f}%/yr fall {res[(c, k, p, mode)][5]['dd']:.0f}%, TEST {res[(c, k, p, mode)][4]['tot']:+.1f}%"
                              for c in data)
                print(f"R|   key {k} ATR {p}: {s}", flush=True)


if __name__ == "__main__":
    main()
