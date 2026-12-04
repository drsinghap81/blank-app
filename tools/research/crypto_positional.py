"""Positional option structures on BTC / ETH with REAL Deribit prices (4 Dec 2026, Amritpal: "Do positional options strategies work
like iron condor iron fly ratio spreads" -> "I told to check on btc and eth").

Data: Deribit history API daily (1D) candles of each option (close = last trade of the UTC day) and the coin's perpetual; expired options
included. Last 2 years of Friday 08:00 UTC expiries (weekly) and last-Friday expiries (monthly).
Structures (all held to the 08:00 UTC settlement unless stated; settlement value = intrinsic at the perpetual's 08:00 open):
  IC  iron condor : sell put / call s% away, buy wings w% beyond      (weekly: s 5 / 8 / 10, w 5; monthly: s 10 / 15, w 5 / 10)
  IF  iron fly    : sell ATM put + call, buy wings w% away          (w 5 / 10)
  PR / CR ratio   : buy 1 put (call) a% away, sell 2 b% away         (monthly: a 0 / 3, b 8 / 12); "+wing" buys 1 more at 2b - a (risk capped)
  IC after a big move: the coin moved >= X% in 10 days and the last 3 days' range < Y% (the Nifty condor filter), weekly IC
Entry: the daily close 7 days (weekly) / 30 days (monthly) before expiry. Strike = the listed one nearest the target that traded.
Costs: Deribit fee 0.03% of the index (cap 12.5% of the price) per leg per side + 3% of the price spread per leg at entry; settlement fee
0.015% of the index per ITM leg. Results in USD per 1 coin of the structure; ROC = P&L / max loss. Recent first. Prints R| lines. PILOT: 8 expiries."""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import pandas as pd
import sys
print("R| start", flush=True)

H = "https://history.deribit.com/api/v2/public/"
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
STEPS = {"BTC": (1000, 2000, 5000, 500), "ETH": (50, 100, 25, 200)}
_C = {}


def call(m, **p):
    q = urllib.parse.urlencode(p)
    for k in range(5):
        try:
            return json.load(urllib.request.urlopen(H + m + "?" + q, timeout=30))["result"]
        except urllib.error.HTTPError as ex:
            if ex.code == 400:
                return None
            time.sleep(1 + 2 * k)
        except Exception:  # noqa: BLE001
            time.sleep(1 + 2 * k)
    return None


def daily(inst, t0, t1, res="1D"):
    key = (inst, t0, t1, res)
    if key in _C:
        return _C[key]
    r = call("get_tradingview_chart_data", instrument_name=inst, start_timestamp=int(t0.timestamp() * 1000), end_timestamp=int(t1.timestamp() * 1000), resolution=res)
    d = None
    if r and r.get("status") == "ok" and r.get("ticks"):
        d = pd.DataFrame(dict(o=r["open"], h=r["high"], l=r["low"], c=r["close"], v=r["volume"]), index=pd.to_datetime(r["ticks"], unit="ms"))
    _C[key] = d
    return d


def iname(cur, exp, k, typ):
    return f"{cur}-{exp.day}{MON[exp.month - 1]}{exp.strftime('%y')}-{int(k)}-{typ}"


def price(cur, exp, target, typ, day, spot):
    """(strike, price in USD) of the listed strike nearest the target that has a close on `day` (UTC date)."""
    cands = sorted({round(target / st) * st for st in STEPS[cur]} | {round(target / st) * st + st for st in STEPS[cur][:2]} |
                   {round(target / st) * st - st for st in STEPS[cur][:2]}, key=lambda k: abs(k - target))
    for k in cands[:6]:
        d = daily(iname(cur, exp, k, typ), day - pd.Timedelta(days=3), exp + pd.Timedelta(days=1))
        if d is None:
            continue
        row = d[d.index == day]
        if len(row) and row.c.iloc[0] > 0:
            return k, float(row.c.iloc[0]) * spot          # option prices are quoted in coin
    return None


def fee(spot, p):
    return min(0.0003 * spot, 0.125 * p)


def settle_val(k, typ, S):
    return max(0.0, S - k) if typ == "C" else max(0.0, k - S)


def structure(cur, exp, day, spot, S_exp, legs):
    """legs: list of (qty (+ buy / - sell), target strike, type). -> dict(pnl, maxloss) in USD per 1 coin, or None"""
    got = []
    for q, tgt, typ in legs:
        r = price(cur, exp, tgt, typ, day, spot)
        if not r:
            return None
        got.append((q, r[0], typ, r[1]))
    if len({(g[1], g[2]) for g in got}) < len(got):
        return None
    cost = sum(abs(q) * (fee(spot, p) + 0.03 * p) for q, k, t, p in got)
    open_ = sum(-q * p for q, k, t, p in got)                       # credit received (+) or paid (-)
    val = sum(q * settle_val(k, t, S_exp) for q, k, t, p in got)
    sfee = sum(abs(q) * min(0.00015 * S_exp, 0.125 * settle_val(k, t, S_exp)) for q, k, t, p in got if settle_val(k, t, S_exp) > 0)
    pnl = open_ + val - cost - sfee
    # max loss on a grid of settlement prices (capped structures); naked ratios: the loss at a 30% move
    grid = [spot * (0.5 + i * 0.01) for i in range(101)]
    worst = min(open_ + sum(q * settle_val(k, t, s) for q, k, t, p in got) - cost for s in grid)
    return dict(pnl=pnl, maxloss=-worst, credit=open_, strikes=[g[1] for g in got])


def fridays(n_weeks, monthly=False):
    t = datetime.now(timezone.utc).replace(hour=8, minute=0, second=0, microsecond=0)
    while t.weekday() != 4 or t > datetime.now(timezone.utc) - timedelta(hours=2):
        t -= timedelta(days=1)
    out = []
    while len(out) < n_weeks:
        if not monthly or (t + timedelta(days=7)).month != t.month:
            out.append(t)
        t -= timedelta(days=7)
    return out


def coin_daily(cur, t0, t1):
    return daily(f"{cur}-PERPETUAL", t0, t1)


def run(cur, pilot):
    rows = []
    t_end = pd.Timestamp.utcnow().tz_localize(None); t_start = t_end - pd.Timedelta(days=800)
    P = coin_daily(cur, t_start, t_end)
    if P is None:
        print(f"R| {cur}: no perpetual data", flush=True); return
    c = P.c; mv = (c / c.shift(10) - 1).abs() * 100; rng = (P.h.rolling(3).max() / P.l.rolling(3).min() - 1) * 100
    for kind, n, dte in (("weekly", 8 if pilot else 104, 7), ("monthly", 3 if pilot else 24, 30)):
        for exp in fridays(n, kind == "monthly"):
            exp = pd.Timestamp(exp.replace(tzinfo=None)); day = exp - pd.Timedelta(days=dte)     # Deribit daily bars run 08:00-08:00 UTC
            if day not in c.index:
                if pilot:
                    print(f"R|   {cur} {exp} day {day} not in perpetual index ({c.index[:2].tolist()} .. {c.index[-2:].tolist()}, {len(c)} bars)", flush=True)
                continue
            spot = float(c[day])                                                     # that UTC day's close
            h1 = daily(f"{cur}-PERPETUAL", exp - pd.Timedelta(hours=1), exp + pd.Timedelta(hours=1), res="60")
            if h1 is None:
                if pilot:
                    print(f"R|   {cur} {exp} no hourly perpetual at expiry", flush=True)
                continue
            S = float(h1[h1.index >= exp].o.iloc[0]) if (h1.index >= exp).any() else float(h1.c.iloc[-1])
            dkey = day; filt = bool(mv.get(dkey, 0) >= 10 and rng.get(dkey, 99) < 6)
            specs = []
            if kind == "weekly":
                for s in (5, 8, 10):
                    specs.append((f"IC short {s}% wings 5%", [(-1, spot * (1 - s / 100), "P"), (1, spot * (1 - (s + 5) / 100), "P"), (-1, spot * (1 + s / 100), "C"), (1, spot * (1 + (s + 5) / 100), "C")]))
                for w in (5, 10):
                    specs.append((f"IF wings {w}%", [(-1, spot, "P"), (-1, spot, "C"), (1, spot * (1 - w / 100), "P"), (1, spot * (1 + w / 100), "C")]))
            else:
                for s, w in ((10, 5), (15, 5), (15, 10)):
                    specs.append((f"IC short {s}% wings {w}%", [(-1, spot * (1 - s / 100), "P"), (1, spot * (1 - (s + w) / 100), "P"), (-1, spot * (1 + s / 100), "C"), (1, spot * (1 + (s + w) / 100), "C")]))
                for w in (10,):
                    specs.append((f"IF wings {w}%", [(-1, spot, "P"), (-1, spot, "C"), (1, spot * (1 - w / 100), "P"), (1, spot * (1 + w / 100), "C")]))
                for a, b in ((0, 8), (3, 12)):
                    for typ, sg in (("P", -1), ("C", 1)):
                        k1, k2 = spot * (1 + sg * a / 100), spot * (1 + sg * b / 100)
                        nm = "PR" if typ == "P" else "CR"
                        specs.append((f"{nm} 1x2 buy {a}% sell 2x {b}%", [(1, k1, typ), (-2, k2, typ)]))
                        specs.append((f"{nm} 1x2 buy {a}% sell 2x {b}% +wing", [(1, k1, typ), (-2, k2, typ), (1, 2 * k2 - k1, typ)]))
            for nm, legs in specs:
                r = structure(cur, exp, day, spot, S, legs)
                if r:
                    rows.append(dict(cur=cur, kind=kind, name=nm, exp=exp, spot=spot, move=(S / spot - 1) * 100, filt=filt, **r))
            print(f"R|   {cur} {kind} {exp:%Y-%m-%d} spot {spot:,.0f} -> {S:,.0f} ({(S / spot - 1) * 100:+.1f}%) priced {sum(1 for x in rows if x['exp'] == exp)}/{len(specs)}", flush=True)
    T = pd.DataFrame(rows)
    if not len(T):
        return
    for (kind, nm), g in T.groupby(["kind", "name"], sort=False):
        for lab, Z in (("all", g), ("after big move", g[g.filt]) if kind == "weekly" and nm.startswith("IC") else (None, None)):
            if lab is None or not len(Z):
                continue
            Z = Z.sort_values("exp"); eq = Z.pnl.cumsum(); dd = (eq - eq.cummax().clip(lower=0)).min()
            rec = Z[Z.exp >= Z.exp.max() - pd.Timedelta(days=365)]
            roc = (Z.pnl / Z.maxloss.clip(lower=Z.spot * 0.005)).mean() * 100
            print(f"R| {cur} {kind} {nm} [{lab}] | {len(Z)} tr won {(Z.pnl > 0).mean() * 100:.0f}% avg ${Z.pnl.mean():+,.0f} ({(Z.pnl / Z.spot * 1e4).mean():+.0f} bp of spot) "
                  f"t {Z.pnl.mean() / Z.pnl.std() * len(Z) ** .5 if len(Z) > 2 else 0:+.1f} avg ROC {roc:+.1f}% worst ${Z.pnl.min():+,.0f} DD ${dd:+,.0f} "
                  f"| last 12m: {len(rec)} tr sum ${rec.pnl.sum():+,.0f} | sum all ${Z.pnl.sum():+,.0f} | avg max loss ${Z.maxloss.mean():,.0f}", flush=True)


if __name__ == "__main__":
    pilot = bool(os.environ.get("PILOT"))
    for cur in ("BTC", "ETH"):
        run(cur, pilot)
