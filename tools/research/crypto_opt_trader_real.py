"""The live 5-minute OPTION TRADER, rule for rule, on BTC / ETH options (4 Dec 2026, Amritpal: "I mean test it on btc and eth options").
The 30 Nov test (claude/crypto-option-trader-us-window-real-options-test.md) took its signal from the COIN's candles; this one runs the
option trader as it is live on Nifty: the signal is read on the OPTION's own 5-minute candles (Deribit, real trades/volume).

Per coin, per UTC day:
  contracts : ATM call + put picked at 00:00 UTC from the index (strike step tried 1000 / 500 BTC, 50 / 25 ETH, the one that trades);
              expiry = (a) "weekly": the nearest Friday expiry at least 2 days away (like Nifty's monthly), (b) "daily": tomorrow's 08:00 UTC.
  signal    : on a completed 5-min candle of the option - RSI(14) crosses above 60, close above the upper Bollinger band (20, 2), close above
              the option's session VWAP (UTC day) and the OTHER option below its own VWAP; CALL only while BTC and ETH are both up on the
              UTC day, PUT only while both are down (the Nifty + Bank Nifty filter). No PCR filter (no Deribit equivalent kept).
  hours     : "all" = any time, flat 23:55 UTC; "US" = signals 13:00-18:00 UTC (the busy hours), flat 19:00 UTC.
  entry     : buy-stop at the signal high + 1 tick, limit 1% above, valid 3 candles; cancelled if the signal low breaks first.
  stop      : the signal low (at least 3% under the entry).  exit (live "ema5_half1", 2 lots): half at entry + 1R, the rest's stop to the
              entry, out on a 5-min close below the 5 EMA, the stop, or the flat time.  Max 3 open, 1 trade per contract at a time.
  cost      : Deribit fee 0.03% of the index (cap 12.5% of the price) a side + 1% of the option price slippage a side; also shown gross.
Result: % of premium a trade, and a book risking 2% of capital a trade (risk = entry - stop). Recent first. PILOT: 20 days."""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "live_server"))
from opt_trader import bb_upper, ema, rsi  # noqa: E402  (the live trader's own indicator code)

H = "https://history.deribit.com/api/v2/public/"
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
STEPS = {"BTC": (1000, 500), "ETH": (50, 25)}
SLIP = 0.01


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


def candles(inst, t0, t1):
    r = call("get_tradingview_chart_data", instrument_name=inst, start_timestamp=int(t0.timestamp() * 1000), end_timestamp=int(t1.timestamp() * 1000), resolution=5)
    if not r or r.get("status") != "ok" or not r.get("ticks"):
        return None
    d = pd.DataFrame(dict(o=r["open"], h=r["high"], l=r["low"], c=r["close"], v=r["volume"]), index=pd.to_datetime(r["ticks"], unit="ms"))
    return d if d.v.sum() > 0 else None


def iname(cur, exp, k, typ):
    return f"{cur}-{exp.day}{MON[exp.month - 1]}{exp.strftime('%y')}-{int(k)}-{typ}"


def expiry(day, kind):
    if kind == "daily":
        return day + timedelta(days=1, hours=8)
    d = day + timedelta(days=2)
    while d.weekday() != 4:
        d += timedelta(days=1)
    return d + timedelta(hours=8)


def pick(cur, day, kind, idx):
    exp = expiry(day, kind)
    for st in STEPS[cur]:
        k = round(idx / st) * st
        C = candles(iname(cur, exp, k, "C"), day, day + timedelta(days=1)); P = candles(iname(cur, exp, k, "P"), day, day + timedelta(days=1))
        if C is not None and P is not None:
            return k, C, P
    return None


def vwap(d):
    tp = (d.h + d.l + d.c) / 3
    cv = d.v.cumsum()
    return ((tp * d.v).cumsum() / cv.replace(0, np.nan)).ffill()


def run_day(C, P, up, dn, idx, hours):
    """trades of one UTC day for one coin's two contracts -> list of (side, entry, exit_avg, risk, gross % of premium)."""
    out = []; open_n = [0]
    V = {"C": vwap(C), "P": vwap(P)}; D = {"C": C, "P": P}
    T = C.index
    flat_t = T[0].normalize() + (pd.Timedelta(hours=19) if hours == "US" else pd.Timedelta(hours=23, minutes=55))
    for side, o in (("C", "P"), ("P", "C")):
        d = D[side]; c = d.c.tolist(); h = d.h.tolist(); l = d.l.tolist(); n = len(c)
        R = rsi(c); B = bb_upper(c); E = ema(c, 5); vw = V[side].tolist(); vo = V[o].reindex(d.index).tolist(); co = D[o].c.reindex(d.index).tolist()
        i = 21; busy_until = -1
        while i < n - 1:
            t = d.index[i] + pd.Timedelta(minutes=5)                     # the candle's close time
            if t >= flat_t:
                break
            ok_h = hours != "US" or (13 <= t.hour < 18)
            filt = (side == "C" and up.get(t, False)) or (side == "P" and dn.get(t, False))
            if (i > busy_until and ok_h and filt and R[i] is not None and R[i - 1] is not None and R[i] > 60 >= R[i - 1]
                    and B[i] is not None and c[i] > B[i] and vw[i] == vw[i] and c[i] > vw[i] and co[i] == co[i] and vo[i] == vo[i] and co[i] < vo[i]):
                tick = 0.0001
                trig = h[i] + tick; lim = trig * 1.01; sl = l[i]
                ent = None
                for j in range(i + 1, min(n, i + 4)):
                    if l[j] < sl:
                        break
                    if h[j] >= trig:
                        px = max(trig, d.o.iloc[j])
                        if px <= lim:
                            ent = (j, px)
                        break
                if ent:
                    j, e = ent; st = min(sl, e * 0.97); r = e - st; half = None; stop = st; x = None
                    for k in range(j, n):
                        tk = d.index[k] + pd.Timedelta(minutes=5)
                        if l[k] <= stop:
                            x = min(stop, d.o.iloc[k]) if k > j else stop; break
                        if half is None and h[k] >= e + r:
                            half = e + r; stop = max(stop, e)
                        if k > j and c[k] < E[k]:
                            x = c[k]; break
                        if tk >= flat_t:
                            x = c[k]; break
                    if x is None:
                        x = c[-1]; k = n - 1
                    avg = (half + x) / 2 if half is not None else x
                    fee = min(0.0003, 0.125 * e) + min(0.0003, 0.125 * avg)      # prices are in coin; 1 contract = 1 coin
                    out.append(dict(t=d.index[j], side=side, e=e, x=avg, risk=r, g=(avg / e - 1) * 100,
                                    net=((avg - e) - SLIP * (e + avg) - fee) / e * 100))
                    busy_until = k
            i += 1
    return out


def report(cur, kind, hours, T):
    if not len(T):
        print(f"R| {cur} {kind} {hours}: no trades", flush=True); return
    end = T.t.max()
    for lab, col in (("net", "net"), ("gross", "g")):
        parts = []
        for per, a in (("last 6m", end - pd.DateOffset(months=6)), ("last 12m", end - pd.DateOffset(years=1))):
            Z = T[T.t >= a]
            if not len(Z):
                continue
            Rm = Z[col] / 100 * Z.e / Z.risk                            # result in R
            eq = (1 + 0.02 * Rm.clip(lower=-1.5)).cumprod(); dd = (eq / eq.cummax() - 1).min()
            parts.append(f"{per}: {len(Z)} tr avg {Z[col].mean():+.1f}% of premium (median {Z[col].median():+.1f}%) won {(Z[col] > 0).mean() * 100:.0f}% "
                         f"avg {Rm.mean():+.2f}R book {(eq.iloc[-1] - 1) * 100:+.1f}% DD {dd * 100:.0f}%")
        print(f"R| {cur} {kind} expiry, {hours} hours | {lab} | " + " | ".join(parts), flush=True)
    for s in ("C", "P"):
        Z = T[T.side == s]
        if len(Z):
            print(f"R|   {cur} {kind} {hours} {'calls' if s == 'C' else 'puts'}: {len(Z)} tr avg net {Z.net.mean():+.1f}% won {(Z.net > 0).mean() * 100:.0f}%", flush=True)


def main():
    pilot = bool(os.environ.get("PILOT")); ndays = 20 if pilot else int(os.environ.get("DAYS") or 365)
    end = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    # coin direction filter: both coins up / down on the UTC day (perpetual 5-min closes vs the day's open)
    res = {}
    for kind in ("weekly", "daily"):
        for cur in ("BTC", "ETH"):
            res[(cur, kind)] = []
    for i in range(ndays):
        day = end - timedelta(days=i)
        perp = {}
        for cur in ("BTC", "ETH"):
            p = candles(f"{cur}-PERPETUAL", day, day + timedelta(days=1))
            perp[cur] = p
        if any(v is None for v in perp.values()):
            if pilot:
                print(f"R| {day:%Y-%m-%d} no perpetual candles: " + ", ".join(f"{k} {'ok' if v is not None else 'none'}" for k, v in perp.items()), flush=True)
            continue
        chg = {cur: perp[cur].c / perp[cur].o.iloc[0] - 1 for cur in perp}
        idx_ = pd.concat(chg, axis=1).dropna()
        up = (idx_ > 0).all(axis=1); dn = (idx_ < 0).all(axis=1)       # keyed by the 5-min candle's CLOSE time (known then)
        up = {t + pd.Timedelta(minutes=5): bool(v) for t, v in up.items()}; dn = {t + pd.Timedelta(minutes=5): bool(v) for t, v in dn.items()}
        for cur in ("BTC", "ETH"):
            idx = float(perp[cur].o.iloc[0])
            for kind in ("weekly", "daily"):
                pk = pick(cur, day, kind, idx)
                if pilot:
                    print(f"R| {day:%Y-%m-%d} {cur} {kind} idx {idx:,.0f} exp {expiry(day, kind):%d%b} -> {'strike ' + str(pk[0]) + f' bars {len(pk[1])}/{len(pk[2])} vol {pk[1].v.sum():.1f}/{pk[2].v.sum():.1f}' if pk else 'no contract'}", flush=True)
                if not pk:
                    continue
                k, C, P = pk
                if pilot and i < 2:
                    from opt_trader import rsi as _r
                    cc = C.c.tolist(); RR = _r(cc); BB = bb_upper(cc); VV = vwap(C).tolist()
                    print(f"R|   sample {cur} {kind} C bars: " + " ".join(f"{x:.4f}" for x in cc[100:112]) + f" | zero-vol bars {(C.v == 0).mean() * 100:.0f}%", flush=True)
                    print(f"R|   cond counts: rsi cross {sum(1 for j in range(1, len(cc)) if RR[j] and RR[j - 1] and RR[j] > 60 >= RR[j - 1])}, "
                          f"above BB {sum(1 for j in range(len(cc)) if BB[j] and cc[j] > BB[j])}, above VWAP {sum(1 for j in range(len(cc)) if VV[j] == VV[j] and cc[j] > VV[j])}, "
                          f"up-filter bars {sum(up.values())}, down {sum(dn.values())}, keys match {sum(1 for t in C.index if (t + pd.Timedelta(minutes=5)) in up)}", flush=True)
                for hours in ("all", "US"):
                    for tr in run_day(C, P, up, dn, idx, hours):
                        res[(cur, kind)].append(dict(tr, hours=hours))
        if i % 30 == 29:
            print(f"R| progress {i + 1} days: " + ", ".join(f"{a} {b} {len(v)}" for (a, b), v in res.items()), flush=True)
    for (cur, kind), L in res.items():
        T = pd.DataFrame(L)
        for hours in ("all", "US"):
            report(cur, kind, hours, T[T.hours == hours] if len(T) else T)


if __name__ == "__main__":
    main()
