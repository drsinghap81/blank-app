"""Textbook 45-day iron condor on BTC / ETH with REAL Deribit daily option prices (4 Dec 2026, Amritpal: "Do these work on btc eth").
Monthly (last-Friday) expiries of the last ~3 years. Entry: the daily close 45 days before the 08:00 UTC expiry. 1 SD = ATM straddle / 0.8
(call + put of the listed strike nearest the perpetual). Shorts 1 SD (and 1.25 SD), wings 0.5 SD beyond (nearest listed strikes).
Managed on daily closes: profit 50% of the credit / loss 2x the credit / out 21 days before expiry, else settle at expiry.
Costs: Deribit 0.03% of the index per leg per side (cap 12.5% of the price) + 3% of each price as spread. USD per 1 coin. R| lines."""
import json, os, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
import pandas as pd
H = "https://history.deribit.com/api/v2/public/"
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
STEP = {"BTC": [500, 1000, 2000, 5000], "ETH": [25, 50, 100, 200]}
_C = {}


def call(m, **p):
    for k in range(5):
        try:
            return json.load(urllib.request.urlopen(H + m + "?" + urllib.parse.urlencode(p), timeout=30))["result"]
        except urllib.error.HTTPError as ex:
            if ex.code == 400:
                return None
            time.sleep(1 + 2 * k)
        except Exception:  # noqa: BLE001
            time.sleep(1 + 2 * k)
    return None


def daily(inst, t0, t1):
    key = (inst, t0, t1)
    if key in _C:
        return _C[key]
    r = call("get_tradingview_chart_data", instrument_name=inst, start_timestamp=int(t0.timestamp() * 1000), end_timestamp=int(t1.timestamp() * 1000), resolution="1D")
    d = None
    if r and r.get("status") == "ok" and r.get("ticks"):
        d = pd.Series(r["close"], index=pd.to_datetime(r["ticks"], unit="ms"))
    _C[key] = d
    return d


def iname(cur, exp, k, t):
    return f"{cur}-{exp.day}{MON[exp.month - 1]}{exp.strftime('%y')}-{int(k)}-{t}"


def series(cur, exp, k, t, d0):
    return daily(iname(cur, exp, k, t), d0 - pd.Timedelta(days=2), exp + pd.Timedelta(days=1))


def find(cur, exp, target, t, d0):
    """nearest listed strike to target that has a close on d0 -> (k, series)"""
    cands = sorted({round(target / s) * s for s in STEP[cur]} | {round(target / s) * s + s for s in STEP[cur][:2]} | {round(target / s) * s - s for s in STEP[cur][:2]}, key=lambda k: abs(k - target))
    for k in cands[:8]:
        s = series(cur, exp, k, t, d0)
        if s is not None and d0 in s.index and s[d0] > 0:
            return k, s
    return None


def last_fridays(n, monthly=True):
    t = datetime.now(timezone.utc).replace(hour=8, minute=0, second=0, microsecond=0); out = []
    while len(out) < n:
        t -= timedelta(days=1)
        if t.weekday() == 4 and (not monthly or (t + timedelta(days=7)).month != t.month) and t < datetime.now(timezone.utc) - timedelta(days=1):
            out.append(t)
    return out


def run(cur, pilot, DTE=45):
    P = daily(f"{cur}-PERPETUAL", pd.Timestamp.utcnow().tz_localize(None) - pd.Timedelta(days=1400), pd.Timestamp.utcnow().tz_localize(None))
    rows = []
    TX = {7: 0, 15: 7, 30: 14, 45: 21, 60: 28}[DTE]
    for exp in last_fridays(4 if pilot else (34 if DTE >= 30 else 140), monthly=DTE >= 30):
        exp = pd.Timestamp(exp.replace(tzinfo=None)); d0 = exp - pd.Timedelta(days=DTE)
        if P is None or d0 not in P.index:
            continue
        f = float(P[d0])
        a = find(cur, exp, f, "C", d0); b = find(cur, exp, f, "P", d0)
        if not a or not b:
            print(f"R|   {cur} {exp:%Y-%m-%d} no ATM prices", flush=True); continue
        sd = (a[1][d0] + b[1][d0]) * f / 0.8          # coin-quoted -> USD
        for kk in (1.0, 1.25):
            legs = {}
            ok = True
            for key, tgt, t, q in (("SP", f - kk * sd, "P", -1), ("SC", f + kk * sd, "C", -1)):
                r = find(cur, exp, tgt, t, d0)
                if not r:
                    ok = False; break
                legs[key] = (r[0], t, q, r[1])
            if not ok:
                continue
            w = 0.5 * sd
            for key, base, t in (("LP", legs["SP"][0] - w, "P"), ("LC", legs["SC"][0] + w, "C")):
                r = find(cur, exp, base, t, d0)
                if not r or (t == "P" and r[0] >= legs["SP"][0]) or (t == "C" and r[0] <= legs["SC"][0]):
                    ok = False; break
                legs[key] = (r[0], t, 1, r[1])
            if not ok:
                continue
            usd = lambda s, d: float(s[d]) * float(P[d]) if d in s.index and d in P.index else None  # noqa: E731
            fee = lambda px, spot: min(0.0003 * spot, 0.125 * px) + 0.03 * px  # noqa: E731
            cr = sum(-q * usd(s, d0) for k_, t, q, s in legs.values()) - sum(fee(usd(s, d0), f) for k_, t, q, s in legs.values())
            width = max(legs["SP"][0] - legs["LP"][0], legs["LC"][0] - legs["SC"][0]); ml = width - cr
            if cr <= 0 or ml <= 0:
                continue
            why, pnl = "expiry", None
            for d in pd.date_range(d0 + pd.Timedelta(days=1), exp - pd.Timedelta(days=1), freq="D"):
                vals = [usd(s, d) for k_, t, q, s in legs.values()]
                if any(v is None for v in vals) or d not in P.index:
                    continue
                close = sum(q * v for (k_, t, q, s), v in zip(legs.values(), vals))
                cost = sum(fee(v, float(P[d])) for v in vals)
                now = cr + close - cost
                left = (exp - d).days
                if now >= 0.5 * cr:
                    why, pnl = "tp", now; break
                if now <= -2 * cr:
                    why, pnl = "stop", now; break
                if TX and left <= TX:
                    why, pnl = "21d", now; break
            if pnl is None:
                S = float(P[exp]) if exp in P.index else f
                pnl = cr + sum(q * (max(0, S - k_) if t == "C" else max(0, k_ - S)) for k_, t, q, s in legs.values())
            rows.append(dict(cur=cur, kk=kk, exp=exp, f=f, cr=cr, ml=ml, pnl=pnl, why=why, roc=pnl / ml))
        if pilot:
            print(f"R|   {cur} {exp:%Y-%m-%d} spot {f:,.0f} 1SD {sd:,.0f} rows {len(rows)}", flush=True)
    T = pd.DataFrame(rows)
    for kk, g in T.groupby("kk") if len(T) else []:
        g = g.sort_values("exp"); eq = g.roc.cumsum(); dd = (eq - eq.cummax()).min(); rec = g[g.exp >= g.exp.max() - pd.Timedelta(days=365)]
        yrs = max(0.5, (g.exp.max() - g.exp.min()).days / 365.25)
        print(f"R| {cur} {DTE}-day condor shorts {kk} SD | {len(g)} tr {g.exp.min():%Y-%m} to {g.exp.max():%Y-%m} won {(g.pnl > 0).mean() * 100:.0f}% | avg return on max loss {g.roc.mean() * 100:+.1f}% "
              f"(sum {g.roc.sum() * 100:+.0f}% = {g.roc.sum() / yrs / 2 * 100:+.0f}%/yr on 2x max loss) | worst {g.roc.min() * 100:+.0f}% worst run {dd * 100:+.0f}% | last 12m sum {rec.roc.sum() * 100:+.0f}% | credit/maxloss {(g.cr / g.ml).median():.2f} | exits {g.why.value_counts().to_dict()}", flush=True)


if __name__ == "__main__":
    pilot = bool(os.environ.get("PILOT"))
    for D in [int(x) for x in os.environ.get("DTES", "7,15,30,60").split(",")]:
        for cur in ("BTC", "ETH"):
            run(cur, pilot, D)
