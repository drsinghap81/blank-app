"""UT Bot with a 200-day average filter on CoinDCX BTC / ETH (29 Nov 2026, Amritpal: "yes" to: buy only above the 200-day, sell only below).
Up = the bar's close is above its 200-day simple average (daily: 200 bars; 4-hour: 1,200 bars = 200 days).
Modes: "buy>200"  long on a Buy signal only while up; a Sell signal exits
       "sell<200" short on a Sell signal only while down; a Buy signal exits
       "trend"    both: long on Buy while up, short on Sell while down; an opposite signal against the trend just exits
Exit variants: "sig" = only the UT signal exits; "sig+200" = also exit at the next open once the close crosses the 200-day line.
Same grid / split / costs as ut_bot_tune.py: settings PICKED to 31 Dec 2024, TESTED 2025 -> now. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ut_bot_crypto as u  # noqa: E402
import ut_bot_tune as t  # noqa: E402

MODES = ["buy>200", "sell<200", "trend"]


def run(df, sig, up, ok, mode, x200):
    o = df.Open.to_numpy(float); c = df.Close.to_numpy(float); idx = df.index; n = len(c)
    pos, ent = 0, 0.0; rets = []
    for i in range(50, n - 1):
        if not ok[i]:
            continue
        want = pos; s = sig[i]
        if s > 0:
            want = 1 if (up[i] and mode in ("buy>200", "trend")) else 0
        elif s < 0:
            want = -1 if ((not up[i]) and mode in ("sell<200", "trend")) else 0
        if x200 and ((pos > 0 and not up[i]) or (pos < 0 and up[i])):
            want = 0 if want == pos else want
        if want == pos:
            continue
        px = o[i + 1]
        if pos:
            rets.append((idx[i + 1], pos * (px / ent - 1) - 2 * u.SIDE_COST)); pos = 0
        if want:
            pos, ent = want, px
    if pos:
        rets.append((idx[-1], pos * (c[-1] / ent - 1)))
    return rets


def main():
    data = {}
    for coin, pair in u.ct.PAIRS.items():
        d1 = u.fetch(pair, "1D", u.NOW - 2000 * 86400, 400)
        h1 = u.fetch(pair, "60", int(d1.index[0].timestamp()), 20)
        data[coin] = {"daily": (d1, 200), "4-hour": (u.group(h1, "4h"), 1200)}
    for tf in ("daily", "4-hour"):
        res = {}
        for coin in data:
            df, L = data[coin][tf]; df = df[(df.High >= df.Low) & (df.Low > 0)]
            ma = df.Close.rolling(L).mean(); up = (df.Close > ma).to_numpy(); ok = ma.notna().to_numpy()
            a = df.index[max(50, int(np.argmax(ok)))]; end = df.index[-1] + pd.Timedelta(days=1)
            bh_tr = (df.Close[df.index < t.SPLIT].iloc[-1] / df.Close[df.index >= a].iloc[0] - 1) * 100
            bh_te = (df.Close.iloc[-1] / df.Close[df.index >= t.SPLIT].iloc[0] - 1) * 100
            print(f"R| ===== {coin} {tf}: PICK {a:%Y-%m-%d} -> 2024-12-31 (hold {bh_tr:+.0f}%), TEST 2025 -> {df.index[-1]:%Y-%m-%d} (hold {bh_te:+.0f}%)", flush=True)
            for k in t.KEYS:
                for p in t.PERS:
                    sig = u.ut(df, k, p)
                    for mode in MODES:
                        for x in (False, True):
                            R = run(df, sig, up, ok, mode, x)
                            res[(coin, k, p, mode, x)] = (t.st(R, a, t.SPLIT), t.st(R, t.SPLIT, end), t.st(R, a, end))
        for mode in MODES:
            for x in (False, True):
                lab = f"{tf} {mode} exit {'sig+200' if x else 'sig'}"
                print(f"R| --- {lab}", flush=True)
                for coin in data:
                    rows = sorted(((v[0]["score"], k, p, v) for (c, k, p, m, xx), v in res.items() if c == coin and m == mode and xx == x), key=lambda z: -z[0])
                    for sc, k, p, (tr, te, al) in rows[:2]:
                        print(f"R|   {coin} best-on-pick key {k} ATR {p:<2}: PICK {tr['cagr']:+6.1f}%/yr fall {tr['dd']:6.1f}% ({tr['n']})  ->  "
                              f"TEST {te['tot']:+6.1f}% fall {te['dd']:6.1f}% ({te['n']})", flush=True)
                    te_all = [v[1]["tot"] for (c, k, p, m, xx), v in res.items() if c == coin and m == mode and xx == x]
                    tr_all = [v[0]["cagr"] for (c, k, p, m, xx), v in res.items() if c == coin and m == mode and xx == x]
                    print(f"R|   {coin} all 90 settings: PICK median {np.median(tr_all):+.1f}%/yr ({np.mean(np.array(tr_all) > 0) * 100:.0f}% positive); "
                          f"TEST median {np.median(te_all):+.1f}% ({np.mean(np.array(te_all) > 0) * 100:.0f}% positive)", flush=True)
                both = sorted(((sum(res[(c, k, p, mode, x)][0]["score"] for c in data), k, p) for k in t.KEYS for p in t.PERS), key=lambda z: -z[0])[:2]
                for sc, k, p in both + [(0, 4.5, 7), (0, 2, 1)]:
                    s = "  ".join(f"{c}: PICK {res[(c, k, p, mode, x)][0]['cagr']:+.1f}%/yr fall {res[(c, k, p, mode, x)][0]['dd']:.0f}% -> TEST {res[(c, k, p, mode, x)][1]['tot']:+.1f}% fall {res[(c, k, p, mode, x)][1]['dd']:.0f}%"
                                  f" | ALL {res[(c, k, p, mode, x)][2]['cagr']:+.1f}%/yr fall {res[(c, k, p, mode, x)][2]['dd']:.0f}%" for c in data)
                    print(f"R|   {'ONE setting' if sc else 'fixed'} key {k} ATR {p}: {s}", flush=True)


if __name__ == "__main__":
    main()
