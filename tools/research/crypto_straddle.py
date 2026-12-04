"""BTC / ETH short straddle on the DAILY expiry - the crypto version of the Nifty expiry-day straddle (4 Dec 2026, Amritpal: "can you check
BTC ETH straddle version as done for nifty"). Nifty rule that worked: sell the ATM CE + PE on expiry day at 09:20 (about 6 hours before the
15:30 expiry), 30% stop on each leg, the other leg runs, out at 15:15.

Crypto: Deribit lists an option expiry every day at 08:00 UTC (13:30 IST), so every day is an "expiry day". Real option trades from Deribit's
public history (history.deribit.com; CoinDCX keeps no option history).
  entry : H hours before the 08:00 UTC expiry (H = 24, 12, 6, 3, 1) - strike = the listed one near the index whose call and put trade
          closest in price in the first 20 minutes; each leg sold at its own first trade at/after the entry (within 30 min, else skipped).
  stop  : per leg, X% above its sell price (X = 20 / 30 / 50 / none); the leg is bought back at the first trade at or above the stop
          (that trade's price - gaps make it worse than the stop). Variant "BE": after the first stop, the other leg's stop goes to its
          sell price.
  exit  : held to the 08:00 UTC settlement (value = intrinsic at Deribit's index at expiry), or bought back 15 min before (last trade).
  cost  : Deribit fee 0.03% of the index, capped at 12.5% of the premium, per side (settlement fee 0.015%), plus a spread allowance of 3%
          of the option price per traded side.
Result in USD per 1 coin of each leg; also % of the index (bp) and per year. Recent periods first. Prints R| lines. PILOT: 25 days."""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

H = "https://history.deribit.com/api/v2/public/"
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
STEP = {"BTC": 500, "ETH": 25}
SPREAD = 0.03


def call(m, **p):
    q = urllib.parse.urlencode(p)
    for k in range(5):
        try:
            return json.load(urllib.request.urlopen(H + m + "?" + q, timeout=30))["result"]
        except urllib.error.HTTPError as ex:
            if ex.code == 400 or k == 4:
                raise
            time.sleep(1.5 + 2 * k)
        except Exception:  # noqa: BLE001
            if k == 4:
                raise
            time.sleep(1.5 + 2 * k)


def trades_inst(name, t0, t1):
    out = []; s = int(t0.timestamp() * 1000); e = int(t1.timestamp() * 1000)
    for _ in range(30):
        try:
            r = call("get_last_trades_by_instrument_and_time", instrument_name=name, start_timestamp=s, end_timestamp=e, count=1000, sorting="asc")
        except urllib.error.HTTPError as ex:              # that strike / expiry was never listed
            if ex.code == 400:
                return []
            raise
        tr = r.get("trades") or []; out += tr
        if not r.get("has_more") or not tr:
            break
        s = tr[-1]["timestamp"] + 1
    return [(t["timestamp"] / 1000, t["price"] * t["index_price"], t["index_price"]) for t in out]


def index_at(cur, t):
    r = call("get_last_trades_by_currency_and_time", currency=cur, kind="option", start_timestamp=int(t.timestamp() * 1000),
             end_timestamp=int((t + timedelta(minutes=30)).timestamp() * 1000), count=1, sorting="asc")
    tr = r.get("trades") or []
    return tr[0]["index_price"] if tr else None


def iname(cur, exp, k, typ):
    return f"{cur}-{exp.day}{MON[exp.month - 1]}{exp.strftime('%y')}-{int(k)}-{typ}"


def fee(idx, px):
    return min(0.0003 * idx, 0.125 * px) + SPREAD * px


def day_case(cur, exp, hrs):
    """one straddle: legs' trade paths from the entry to the expiry, or None"""
    t_in = exp - timedelta(hours=hrs)
    idx = index_at(cur, t_in)
    if not idx:
        return None
    st = STEP[cur]; k0 = round(idx / st) * st
    best = None
    for k in sorted({k0 + i * st for i in (-2, -1, 0, 1, 2)}, key=lambda k: abs(k - idx)):
        C = trades_inst(iname(cur, exp, k, "C"), t_in, exp + timedelta(minutes=1)); P = trades_inst(iname(cur, exp, k, "P"), t_in, exp + timedelta(minutes=1))
        c0 = [x for x in C if x[0] <= t_in.timestamp() + 1800]; p0 = [x for x in P if x[0] <= t_in.timestamp() + 1800]
        if c0 and p0:
            g = abs(c0[0][1] - p0[0][1])
            if best is None or g < best[0]:
                best = (g, k, C, P)
            if best and best[1] == k and g < 0.1 * (c0[0][1] + p0[0][1]):
                break
    if not best:
        return None
    _, k, C, P = best
    settle = index_at(cur, exp - timedelta(minutes=2)) or idx
    return dict(k=k, idx=idx, C=C, P=P, settle=settle, t_in=t_in.timestamp(), exp=exp.timestamp())


def sim(case, stop, be=False, hold=True):
    legs = {}; pnl = 0.0; cost = 0.0
    for typ, T in (("C", case["C"]), ("P", case["P"])):
        e = T[0][1]; legs[typ] = dict(T=T, e=e, stop=e * (1 + stop) if stop else None, out=None, at=None)
        cost += fee(case["idx"], e)
    cut = case["exp"] - (0 if hold else 900)
    # walk both legs' trades in time order
    ev = sorted([(x[0], typ, x[1]) for typ, L in legs.items() for x in L["T"][1:] if x[0] < cut])
    for ts, typ, px in ev:
        L = legs[typ]
        if L["out"] is not None or L["stop"] is None:
            continue
        if px >= L["stop"]:
            L["out"] = px; L["at"] = ts; cost += fee(case["idx"], px)
            o = legs["P" if typ == "C" else "C"]
            if be and o["out"] is None:
                o["stop"] = o["e"]
    for typ, L in legs.items():
        if L["out"] is None:
            if hold:
                v = max(0.0, case["settle"] - case["k"]) if typ == "C" else max(0.0, case["k"] - case["settle"])
                L["out"] = v; cost += min(0.00015 * case["idx"], 0.125 * v)
            else:
                last = [x[1] for x in L["T"] if x[0] < cut]
                L["out"] = last[-1] if last else L["e"]; cost += fee(case["idx"], L["out"])
        pnl += L["e"] - L["out"]
    nst = sum(1 for L in legs.values() if L["at"] is not None)
    return pnl - cost, nst, legs["C"]["e"] + legs["P"]["e"]


def report(cur, R):
    if not len(R):
        print(f"R| {cur}: no straddles priced", flush=True); return
    end = R.day.max()
    for col in [c for c in R.columns if c.startswith("r_")]:
        for hrs in sorted(R.hrs.unique(), reverse=True):
            parts = []
            for per, a in (("last 6m", end - pd.DateOffset(months=6)), ("last 12m", end - pd.DateOffset(years=1)), ("all", R.day.min())):
                Z = R[(R.hrs == hrs) & (R.day >= a)]
                if not len(Z):
                    continue
                v = Z[col]; bp = (Z[col] / Z.idx * 1e4)
                eq = v.cumsum(); dd = (eq - eq.cummax().clip(lower=0)).min()
                parts.append(f"{per}: {len(v)}d avg ${v.mean():+,.0f} ({bp.mean():+.1f} bp of index) t {v.mean() / v.std() * len(v) ** .5:+.1f} won {(v > 0).mean() * 100:.0f}% worst ${v.min():+,.0f} DD ${dd:+,.0f}")
            print(f"R| {cur} {hrs}h before expiry | {col[2:]} | " + " | ".join(parts), flush=True)
    for hrs in sorted(R.hrs.unique(), reverse=True):
        Z = R[R.hrs == hrs]
        print(f"R| {cur} {hrs}h: premium avg ${Z.prem.mean():,.0f} ({(Z.prem / Z.idx * 1e4).mean():.0f} bp); legs stopped at 30%: 0 {(Z.n30 == 0).mean() * 100:.0f}% / 1 {(Z.n30 == 1).mean() * 100:.0f}% / 2 {(Z.n30 == 2).mean() * 100:.0f}%", flush=True)


def main():
    pilot = bool(os.environ.get("PILOT"))
    end = datetime.now(timezone.utc).replace(hour=8, minute=0, second=0, microsecond=0) - timedelta(days=1)
    ndays = 25 if pilot else int(os.environ.get('DAYS') or 180)
    for cur in ("BTC", "ETH"):
        rows = []; miss = 0
        for i in range(ndays):
            exp = end - timedelta(days=i)
            for hrs in (24, 6, 1):
                try:
                    case = day_case(cur, exp, hrs)
                except Exception as ex:  # noqa: BLE001
                    print(f"R| {cur} {exp:%Y-%m-%d} {hrs}h error {str(ex)[:80]}", flush=True); case = None
                if not case:
                    miss += 1; continue
                r = dict(day=pd.Timestamp(exp.date()), hrs=hrs, idx=case["idx"])
                for s in (0.2, 0.3, 0.5, None):
                    v, n, prem = sim(case, s); r[f"r_stop {int(s * 100) if s else 'none'}% hold"] = v
                    if s == 0.3:
                        r["n30"] = n; r["prem"] = prem
                r["r_stop 30% BE hold"] = sim(case, 0.3, be=True)[0]
                r["r_stop 30% out 15m early"] = sim(case, 0.3, hold=False)[0]
                rows.append(r)
            if i % 30 == 29:
                print(f"R| {cur} progress {i + 1} days, {len(rows)} straddles, {miss} skipped", flush=True)
        R = pd.DataFrame(rows)
        print(f"R| ===== {cur}: {len(R)} straddles priced, {miss} skipped (no trades near entry)", flush=True)
        report(cur, R)


if __name__ == "__main__":
    main()
