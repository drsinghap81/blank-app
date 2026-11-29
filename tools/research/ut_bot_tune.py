"""UT Bot tuning on CoinDCX BTC / ETH, three modes (29 Nov 2026, Amritpal: "can you fine tune these parameters for three things, buy
only, sell only, both").
Grid: key 0.5-5 (step 0.5) x ATR period 1, 2, 3, 5, 7, 10, 14, 20, 30; daily and 4-hour bars.
Modes: buy = long on Buy, flat on Sell; sell = short on Sell, flat on Buy; both = always in, stop and reverse.
Honest split: settings are PICKED on data to 31 Dec 2024 (TRAIN) and then shown on 1 Jan 2025 -> now (TEST, never seen while picking).
Pick score = TRAIN CAGR / |worst fall| (return per unit of pain), needing >= 10 trades. Also the best ONE setting for both coins
(sum of TRAIN scores). Fill at the next bar's open, cost 0.15% a round trip, 1x, compounded. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ut_bot_crypto as u  # noqa: E402

KEYS = [0.5, 1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5, 5]
PERS = [1, 2, 3, 5, 7, 10, 14, 20, 30]
SPLIT = pd.Timestamp("2025-01-01")


def run(df, sig, mode):
    o = df.Open.to_numpy(float); c = df.Close.to_numpy(float); idx = df.index; n = len(c)
    pos, ent = 0, 0.0; rets = []
    for i in range(50, n - 1):
        s = sig[i]
        if not s:
            continue
        want = s if mode == "both" else ((1 if s > 0 else 0) if mode == "buy" else (-1 if s < 0 else 0))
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


def st(rets, a, b):
    r = np.array([x[1] for x in rets if a <= x[0] < b])
    if not len(r):
        return dict(n=0, cagr=0.0, dd=0.0, tot=0.0, score=-9)
    eq = np.cumprod(1 + r); pk = np.maximum.accumulate(np.r_[1, eq])[1:]; dd = min(0, (eq / pk - 1).min()) * 100
    yrs = max(0.5, (b - a).days / 365.25); tot = (eq[-1] - 1) * 100
    cagr = (eq[-1] ** (1 / yrs) - 1) * 100 if eq[-1] > 0 else -100
    return dict(n=len(r), cagr=round(cagr, 1), dd=round(dd, 1), tot=round(tot, 1), score=cagr / max(5, abs(dd)) if len(r) >= 10 else -9)


def main():
    data = {}
    for coin, pair in u.ct.PAIRS.items():
        d1 = u.fetch(pair, "1D", u.NOW - 2000 * 86400, 400)
        h1 = u.fetch(pair, "60", int(d1.index[0].timestamp()), 20)
        data[coin] = {"daily": d1, "4-hour": u.group(h1, "4h")}
    for tf in ("daily", "4-hour"):
        res = {}
        for coin in data:
            df = data[coin][tf]; df = df[(df.High >= df.Low) & (df.Low > 0)]
            a = df.index[50]; end = df.index[-1] + pd.Timedelta(days=1)
            bh_tr = (df.Close[df.index < SPLIT].iloc[-1] / df.Close.iloc[50] - 1) * 100
            bh_te = (df.Close.iloc[-1] / df.Close[df.index >= SPLIT].iloc[0] - 1) * 100
            print(f"R| ===== {coin} {tf}: TRAIN {a:%Y-%m-%d} -> 2024-12-31 (hold {bh_tr:+.0f}%), TEST 2025-01-01 -> {df.index[-1]:%Y-%m-%d} (hold {bh_te:+.0f}%)", flush=True)
            for k in KEYS:
                for p in PERS:
                    sig = u.ut(df, k, p)
                    for mode in ("buy", "sell", "both"):
                        R = run(df, sig, mode)
                        res[(coin, k, p, mode)] = (st(R, a, SPLIT), st(R, SPLIT, end))
        for mode in ("buy", "sell", "both"):
            print(f"R| --- {tf} {mode.upper()} ONLY" if mode != "both" else f"R| --- {tf} BOTH SIDES", flush=True)
            for coin in data:
                rows = sorted(((v[0]["score"], k, p, v) for (c, k, p, m), v in res.items() if c == coin and m == mode), key=lambda x: -x[0])
                for sc, k, p, (tr, te) in rows[:3]:
                    print(f"R|   {coin} best-on-train key {k} ATR {p:<2}: TRAIN CAGR {tr['cagr']:+6.1f}% fall {tr['dd']:6.1f}% ({tr['n']} trades)  ->  "
                          f"TEST total {te['tot']:+6.1f}% fall {te['dd']:6.1f}% ({te['n']} trades)", flush=True)
                med = np.median([v[1]["tot"] for (c, k, p, m), v in res.items() if c == coin and m == mode])
                pos = np.mean([v[1]["tot"] > 0 for (c, k, p, m), v in res.items() if c == coin and m == mode]) * 100
                print(f"R|   {coin} all {len(KEYS) * len(PERS)} settings on TEST: median {med:+.1f}%, {pos:.0f}% of settings positive", flush=True)
            both = sorted(((sum(res[(c, k, p, mode)][0]["score"] for c in data), k, p) for k in KEYS for p in PERS), key=lambda x: -x[0])[:3]
            for sc, k, p in both:
                s = "  ".join(f"{c}: TRAIN {res[(c, k, p, mode)][0]['cagr']:+.1f}%/yr fall {res[(c, k, p, mode)][0]['dd']:.0f}% -> TEST {res[(c, k, p, mode)][1]['tot']:+.1f}% fall {res[(c, k, p, mode)][1]['dd']:.0f}%" for c in data)
                print(f"R|   ONE setting for both coins key {k} ATR {p}: {s}", flush=True)
            r21 = "  ".join(f"{c}: TEST {res[(c, 2, 1, mode)][1]['tot']:+.1f}%" for c in data)
            print(f"R|   your key 2 ATR 1: {r21}", flush=True)


if __name__ == "__main__":
    main()
