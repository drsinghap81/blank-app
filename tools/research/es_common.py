"""Shared helpers for Edge Scout research scripts (12 Dec 2026): price panels, trade-level exits, a risk-sized
portfolio with daily mark-to-market, and windowed stats. Public textbook / published ideas only."""
import os
import sys
import time

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
from global_universe import symbols  # noqa: E402

PILOT = bool(os.environ.get("PILOT"))


def load_panel(market="NSE", start="2012-01-01", limit=None, cols="OHLCV"):
    u = symbols(market)
    if "board" in u:
        u = u[u.board == "main"] if (u.board == "main").any() else u
    tick = sorted(set(u.ticker))
    if limit:
        tick = tick[:limit]
    F = {k: {} for k in cols}
    names = dict(O="Open", H="High", L="Low", C="Close", V="Volume")
    for i in range(0, len(tick), 200):
        ch = tick[i:i + 200]; d = None
        for _ in range(3):
            try:
                d = yf.download(ch, start=start, auto_adjust=True, progress=False, group_by="column", threads=True); break
            except Exception as e:  # noqa: BLE001
                print("retry", e, flush=True); time.sleep(20)
        if d is None or d.empty:
            continue
        for t in ch:
            try:
                for k in cols:
                    F[k][t] = d[names[k]][t]
            except Exception:  # noqa: BLE001
                pass
        if i % 1000 == 0:
            print("R| loaded", market, i + len(ch), flush=True)
    P = {k: pd.DataFrame(v) for k, v in F.items()}
    idx = P["C"].index
    P = {k: v.reindex(idx) for k, v in P.items()}
    bad = P["C"] <= 0
    if "O" in P:
        bad = bad | (P["O"] <= 0) | (P["H"] < P["L"])
    for k in P:
        P[k] = P[k].mask(bad)
    P["C"].index = pd.to_datetime(P["C"].index).tz_localize(None)
    for k in P:
        P[k].index = P["C"].index
    return P


def ema(a, n):
    return pd.Series(a).ewm(span=n, adjust=False).mean().to_numpy()


def sma(a, n):
    return pd.Series(a).rolling(n, min_periods=n).mean().to_numpy()


def run_exit(o, h, l, c, j0, entry, stop, mode, e21=None, s50=None, maxhold=250):
    """Entered at index j0 at price entry (buy-stop or open). Returns (exit_idx, exit_price).
    Daily bars: a stop touched on the entry day counts (conservative). Stop before target on the same day."""
    n = len(c)
    if l[j0] <= stop:
        return j0, stop
    half = False; hp = None
    j = j0 + 1
    while j < n:
        if np.isnan(c[j]):
            j += 1; continue
        if o[j] <= stop:
            px = o[j]; return j, (0.5 * hp + 0.5 * px) if half else px
        if l[j] <= stop:
            return j, (0.5 * hp + 0.5 * stop) if half else stop
        if mode == "half20" and not half and h[j] >= entry * 1.20:
            half = True; hp = max(o[j], entry * 1.20); stop = max(stop, entry)     # rest at breakeven or better
        line = s50 if mode == "s50" else e21
        if c[j] < line[j] and j + 1 < n and not np.isnan(o[j + 1]):
            px = o[j + 1]; return j + 1, (0.5 * hp + 0.5 * px) if half else px
        if j - j0 >= maxhold:
            return j, (0.5 * hp + 0.5 * c[j]) if half else c[j]
        j += 1
    return n - 1, (0.5 * hp + 0.5 * c[n - 1]) if half else c[n - 1]


def portfolio(C, trades, cost, risk=0.01, slots=10, cap=0.20, equal=False, start=None):
    """trades: list of dicts e (entry idx), x (exit idx), j (col), px, xp (exit price), stop, rk (higher first).
    Risk sizing (risk of equity / (px-stop)), capped at cap x equity; equal=True -> 1/slots of equity each.
    Daily mark-to-market on closes. Returns equity Series and a trades DataFrame (date, net return, R)."""
    Cv = C.ffill().values; idx = C.index
    d0 = 0 if start is None else idx.searchsorted(pd.Timestamp(start))
    by = {}
    for t in trades:
        if t["e"] >= d0:
            by.setdefault(t["e"], []).append(t)
    cash = 1.0; pos = []; curve = []; done = []
    for d in range(d0, len(idx)):
        keep = []
        for p in pos:                                       # exits first (at today's prices)
            if not np.isfinite(p["xp"]):
                p["xp"] = Cv[d, p["j"]] if np.isfinite(Cv[d, p["j"]]) else p["px"]
            if p["x"] == d:
                cash += p["q"] * p["xp"] * (1 - cost / 2)
                r = p["xp"] / p["px"] - 1 - cost
                done.append((idx[d], r, r / max(1e-9, 1 - p["stop"] / p["px"]) if p["stop"] else np.nan))
            else:
                keep.append(p)
        pos = keep
        eqv = cash + sum(p["q"] * Cv[d - 1, p["j"]] for p in pos) if d > 0 else cash
        for t in sorted(by.get(d, []), key=lambda z: -z["rk"]):
            if len(pos) >= slots or any(p["j"] == t["j"] for p in pos):
                continue
            px = t["px"]
            if equal or not t["stop"]:
                q = eqv / slots / px
            else:
                q = min(risk * eqv / max(px - t["stop"], 1e-6 * px), cap * eqv / px)
            q = min(q, cash / (px * (1 + cost / 2)))
            if q * px < 0.01 * eqv:
                continue
            cash -= q * px * (1 + cost / 2)
            p = dict(t); p["q"] = q
            if not np.isfinite(t["xp"]):
                t["xp"] = p["xp"] = Cv[d, t["j"]] if np.isfinite(Cv[d, t["j"]]) else px
            if t["x"] == d:                                  # in and out the same day
                cash += q * t["xp"] * (1 - cost / 2)
                r = t["xp"] / px - 1 - cost
                done.append((idx[d], r, r / max(1e-9, 1 - t["stop"] / px) if t["stop"] else np.nan))
            else:
                pos.append(p)
        curve.append(cash + sum(p["q"] * Cv[d, p["j"]] for p in pos))
    return pd.Series(curve, index=idx[d0:]), pd.DataFrame(done, columns=["d", "r", "R"])


def stats(eq, tr, a, b):
    e = eq[(eq.index >= a) & (eq.index <= b)]
    t = tr[(tr.d >= a) & (tr.d <= b)] if len(tr) else tr
    if len(e) < 20:
        return "n/a"
    yrs = (e.index[-1] - e.index[0]).days / 365.25
    cagr = (e.iloc[-1] / e.iloc[0]) ** (1 / max(yrs, 0.05)) - 1; dd = (e / e.cummax() - 1).min()
    run = worst = 0
    for r in (t.r if len(t) else []):
        run = run + 1 if r <= 0 else 0; worst = max(worst, run)
    n = len(t)
    pf = t.r[t.r > 0].sum() / max(1e-9, -t.r[t.r <= 0].sum()) if n else 0
    R = t.R.mean() if n and "R" in t and t.R.notna().any() else float("nan")
    return (f"CAGR {cagr * 100:+.1f}% DD {dd * 100:.1f}% MAR {cagr / abs(dd) if dd else 0:.2f} trades {n} "
            f"win {100 * (t.r > 0).mean() if n else 0:.0f}% avg {100 * t.r.mean() if n else 0:+.2f}% R {R:+.2f} PF {pf:.2f} loss-run {worst}")


def windows(end):
    return [("last 12m", end - pd.Timedelta(days=365), end), ("2023+ (test)", pd.Timestamp("2023-01-01"), end),
            ("2016-22 (train)", pd.Timestamp("2016-01-01"), pd.Timestamp("2022-12-31")), ("2016+", pd.Timestamp("2016-01-01"), end)]


def by_year(eq, y0=2016):
    out = []
    for Y in range(eq.index[-1].year, y0 - 1, -1):
        s = eq[eq.index.year == Y]
        if len(s) > 5:
            prev = eq[eq.index.year == Y - 1]
            base = prev.iloc[-1] if len(prev) else s.iloc[0]
            out.append(f"{Y} {(s.iloc[-1] / base - 1) * 100:+.0f}")
    return ", ".join(out)


def report(name, eq, tr):
    end = eq.index[-1]
    for w, a, b in windows(end):
        print(f"R| {name} | {w}: {stats(eq, tr, a, b)}", flush=True)
    print(f"R| {name} | by year: {by_year(eq)}", flush=True)
