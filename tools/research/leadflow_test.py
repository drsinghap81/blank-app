"""LeadFlow 'accumulation-to-expansion' swing strategy on NSE (5 Dec 2026, Amritpal: "Test leadflow").
Public repo kanikakataria75-ship-it/leadflow has NO licence, so this is our own code from its published rules (README +
the parameter descriptions), simplified where their scorer is discretionary:
  admission  : close >= 1.20 x the lowest close of the last 10 sessions AND close within 5% of the 252-day high;
               price 100-5000, 20-day traded value >= Rs 1 cr (their floor; also run at Rs 10 cr)
  big box    : within 30 bars of admission - anchored at the highest high of the last 20/30/45/60/90 bars (shortest
               that works), running to today, 10-45 bars long, 15-25% tall (top = that high, bottom = lowest low since)
  small box  : the last 5-22 bars (longest that works), edges = 2nd highest high / 2nd lowest low (one wick trimmed),
               5-10% tall, inside the big box (2% of its height tolerance)
  entry      : first close > small-box top x 1.001 within 40 bars of the box (box void if a close < big-box bottom)
               -> buy at the next open
  stop       : closing basis; start = max(big-box bottom, entry - 2.5 x ATR14), then trails (highest close - 2.5 x ATR14)
  exits      : sell 50% at +12% and 20% at +20% (intraday at the level), the rest on the stop or after 25 bars
  sizing     : 1% of equity at risk (risk/share >= 2% of price), at most 3 positions, max 40% of equity each
  costs      : their 0.585% round trip, and our 0.4%
  ranking    : when more breakouts than slots, the strongest 6-month return first
Baseline: a random liquid stock with the same entry timing, stop, ladder and sizing.
Universe: NSE main board today's list (survivors; theirs = Nifty Midcap 150 + Smallcap 250 today, also survivors).
R| lines: windows newest first, by year, trades, win, avg, worst losing run."""
import os
import sys
import time

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402

PILOT = bool(os.environ.get("PILOT"))


def load():
    u = symbols("NSE"); u = u[u.board == "main"] if "board" in u else u
    tick = sorted(u.ticker)
    if PILOT:
        tick = tick[:250]
    F = {k: {} for k in "OHLCV"}
    for i in range(0, len(tick), 200):
        ch = tick[i:i + 200]; d = None
        for _ in range(3):
            try:
                d = yf.download(ch, start="2012-01-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
            except Exception as e:  # noqa: BLE001
                print("retry", e, flush=True); time.sleep(20)
        if d is None or d.empty:
            continue
        for t in ch:
            try:
                for k, col in zip("OHLCV", ("Open", "High", "Low", "Close", "Volume")):
                    F[k][t] = d[col][t]
            except Exception:  # noqa: BLE001
                pass
    P = {k: pd.DataFrame(v) for k, v in F.items()}
    idx = P["C"].index; P = {k: v.reindex(idx) for k, v in P.items()}
    bad = (P["C"] <= 0) | (P["O"] <= 0) | (P["H"] < P["L"])
    for k in P:
        P[k] = P[k].mask(bad)
    return P


def atr(h, l, c, n=14):
    pc = np.r_[np.nan, c[:-1]]
    tr = np.nanmax(np.vstack([h - l, np.abs(h - pc), np.abs(l - pc)]), axis=0)
    return pd.Series(tr).rolling(n, min_periods=n).mean().to_numpy()


def find_box(h, l, c, t):
    for L in (20, 30, 45, 60, 90):
        if t - L + 1 < 0:
            continue
        a = t - L + 1 + int(np.nanargmax(h[t - L + 1:t + 1]))
        n = t - a + 1
        if not 10 <= n <= 45:
            continue
        top = h[a]; bot = np.nanmin(l[a:t + 1])
        if not (bot > 0 and 0.15 <= top / bot - 1 <= 0.25):
            continue
        hgt = top - bot
        for k in range(min(22, n), 4, -1):
            hh = np.sort(h[t - k + 1:t + 1]); ll = np.sort(l[t - k + 1:t + 1])
            st, sb = hh[-2], ll[1]
            if sb > 0 and 0.05 <= st / sb - 1 <= 0.10 and st <= top + 0.02 * hgt and sb >= bot - 0.02 * hgt:
                return top, bot, st, sb
    return None


def signals(P, minval, rand=False, seed=7):
    """list of (entry_day_index, col, big_bottom, rank) - entry at the next open after the breakout close."""
    O, H, L, C, V = (P[k].values for k in "OHLCV")
    n, m = C.shape
    out = []
    rng = np.random.default_rng(seed)
    val = (P["C"] * P["V"]).rolling(20, min_periods=15).mean().values
    hi252 = P["H"].rolling(252, min_periods=200).max().values
    lo10 = P["C"].rolling(11, min_periods=11).min().values
    r6 = (P["C"] / P["C"].shift(126) - 1).values
    for j in range(m):
        h, l, c = H[:, j], L[:, j], C[:, j]
        adm = np.where((c >= 1.20 * lo10[:, j]) & (c >= 0.95 * hi252[:, j]) & (c >= 100) & (c <= 5000) & (val[:, j] >= minval))[0]
        busy = -1
        for a in adm:
            if a <= busy:
                continue
            ent = None
            for t in range(a, min(a + 31, n - 2)):
                b = find_box(h, l, c, t)
                if b is None:
                    continue
                top, bot, st, sb = b
                for u in range(t + 1, min(t + 41, n - 1)):
                    if np.isnan(c[u]):
                        continue
                    if c[u] < bot:
                        break
                    if c[u] > st * 1.001:
                        ent = (u + 1, bot); break
                break
            if ent:
                e, bot = ent
                if rand:          # same day, a random liquid stock instead
                    ok = np.where((val[e - 1] >= minval) & (C[e - 1] >= 100) & ~np.isnan(C[e]))[0]
                    if len(ok):
                        k = int(rng.choice(ok))
                        lk = np.nanmin(L[max(0, e - 20):e, k])
                        out.append((e, k, lk, rng.random()))
                else:
                    out.append((e, j, bot, r6[e - 1, j]))
                busy = e + 25
            else:
                busy = a + 30
    return out


def simulate(P, sigs, cost, start="2014-01-01"):
    O, H, L, C = (P[k].values for k in "OHLC")
    idx = P["C"].index
    A = {}
    d0 = idx.searchsorted(pd.Timestamp(start))
    by_day = {}
    for e, j, bot, rk in sigs:
        by_day.setdefault(e, []).append((j, bot, rk))
    eq = 1.0; cash = 1.0; pos = []; curve = []; trades = []
    for d in range(d0, len(idx)):
        # entries at today's open
        cands = sorted(by_day.get(d, []), key=lambda x: -np.nan_to_num(x[2], nan=-9))
        for j, bot, rk in cands:
            if len(pos) >= 3 or any(p["j"] == j for p in pos):
                continue
            px = O[d, j]
            if np.isnan(px) or px <= 0:
                continue
            if j not in A:
                A[j] = atr(H[:, j], L[:, j], C[:, j])
            a = A[j][d - 1]
            if np.isnan(a):
                continue
            stop = max(bot, px - 2.5 * a)
            rps = max(px - stop, 0.02 * px)
            val = cash + sum(p["q"] * np.nan_to_num(C[d - 1, p["j"]], nan=p["px"]) for p in pos)
            q = min(0.01 * val / rps, 0.40 * val / px, cash / px)
            if q * px < 0.02 * val:
                continue
            cash -= q * px * (1 + cost / 2)
            pos.append(dict(j=j, d=d, px=px, q=q, q0=q, stop=stop, peak=px, l1=False, l2=False, pnl=-q * px * cost / 2))
        keep = []
        for p in pos:
            j = p["j"]; h, l, c = H[d, j], L[d, j], C[d, j]
            if np.isnan(c):
                keep.append(p); continue
            for flag, lvl, frac in (("l1", 1.12, 0.5), ("l2", 1.20, 0.2)):
                if not p[flag] and h >= p["px"] * lvl:
                    sell = p["q0"] * frac; fill = max(O[d, j], p["px"] * lvl) if d > p["d"] else p["px"] * lvl
                    cash += sell * fill * (1 - cost / 2); p["q"] -= sell; p[flag] = True
                    p["pnl"] += sell * (fill * (1 - cost / 2) - p["px"])
            p["peak"] = max(p["peak"], c)
            a = A[j][d]
            if not np.isnan(a):
                p["stop"] = max(p["stop"], p["peak"] - 2.5 * a)
            if c < p["stop"] or d - p["d"] >= 25:
                cash += p["q"] * c * (1 - cost / 2)
                p["pnl"] += p["q"] * (c * (1 - cost / 2) - p["px"])
                trades.append((idx[d], p["pnl"] / (p["q0"] * p["px"])))
            else:
                keep.append(p)
        pos = keep
        curve.append(cash + sum(p["q"] * np.nan_to_num(C[d, p["j"]], nan=p["px"]) for p in pos))
    return pd.Series(curve, index=idx[d0:]), pd.DataFrame(trades, columns=["d", "r"])


def stats(eq, tr, a, b):
    e = eq[(eq.index >= a) & (eq.index <= b)]; t = tr[(tr.d >= a) & (tr.d <= b)]
    if len(e) < 20:
        return "n/a"
    yrs = (e.index[-1] - e.index[0]).days / 365.25
    cagr = (e.iloc[-1] / e.iloc[0]) ** (1 / max(yrs, 0.05)) - 1; dd = (e / e.cummax() - 1).min()
    run = worst = 0
    for r in t.r:
        run = run + 1 if r <= 0 else 0; worst = max(worst, run)
    pf = t.r[t.r > 0].sum() / max(1e-9, -t.r[t.r <= 0].sum()) if len(t) else 0
    return (f"CAGR {cagr * 100:+.1f}% DD {dd * 100:.1f}% MAR {cagr / abs(dd) if dd else 0:.2f} trades {len(t)} "
            f"win {100 * (t.r > 0).mean() if len(t) else 0:.0f}% avg {100 * t.r.mean() if len(t) else 0:+.2f}% PF {pf:.2f} loss-run {worst}")


def main():
    P = load()
    end = P["C"].index[-1]
    print("R| stocks", P["C"].shape[1], "to", end.date(), flush=True)
    W = [("last 12m", end - pd.Timedelta(days=365), end), ("2022-26 (their window 2)", pd.Timestamp("2022-01-01"), end),
         ("2023+", pd.Timestamp("2023-01-01"), end), ("2015-21 (their window 1)", pd.Timestamp("2015-01-01"), pd.Timestamp("2021-12-31")),
         ("2015+", pd.Timestamp("2015-01-01"), end)]
    nif = yf.download("^NSEI", start="2014-06-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    for w, a, b in W:
        n = nif[(nif.index >= a) & (nif.index <= b)]; y = (n.index[-1] - n.index[0]).days / 365.25
        print(f"R| Nifty | {w}: CAGR {((n.iloc[-1] / n.iloc[0]) ** (1 / y) - 1) * 100:+.1f}% DD {(n / n.cummax() - 1).min() * 100:.1f}%")
    runs = [("LeadFlow Rs1cr, their 0.585% cost", 1e7, False, 0.00585), ("LeadFlow Rs1cr, our 0.4% cost", 1e7, False, 0.004),
            ("LeadFlow Rs10cr liquid, 0.585%", 1e8, False, 0.00585), ("random stock same timing/exits, 0.585%", 1e7, True, 0.00585)]
    for name, mv, rnd, cost in runs:
        S = signals(P, mv, rand=rnd)
        eq, tr = simulate(P, S, cost)
        print(f"R| {name} | signals {len(S)}", flush=True)
        for w, a, b in W:
            print(f"R| {name} | {w}: {stats(eq, tr, a, b)}", flush=True)
        by = [f"{Y} {(eq[eq.index.year == Y].iloc[-1] / eq[eq.index.year == Y].iloc[0] - 1) * 100:+.0f}"
              for Y in range(2014, end.year + 1) if (eq.index.year == Y).sum() > 5]
        print(f"R| {name} | by year: {', '.join(by[::-1])}", flush=True)


if __name__ == "__main__":
    main()
