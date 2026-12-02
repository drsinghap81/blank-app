"""Add to a winning trade on the SECOND attempt to cross a swing high (2 Dec 2026, Amritpal on RATNAVEER: "I want to add on second
attempt to cross swing high").

Trades: the live routes (tf921_long_base_test.trades_for 'live': Cup 9/21 wick entry on 12-23 month bases, Momentum close entry on
24+), full NSE 2007-26, 0.4% costs, open trades marked at the last close. Inside each trade, on daily candles:
  swing high  = a daily high above the 5 highs before and the 5 after (known 5 days later), made after the entry
  first try   = a LATER swing high within 3% of it (0.97x..1.02x) with no daily close above the first one in between
                 -> the level = the higher of the two
  add         : ADD2  intraday trade above the level + 0.15% (one add per trade)
                ADD2C daily close above the level, buy next day above that candle's high + 0.15%
  compare     : ADD1  first cross of any swing high (no failed attempt needed)
                ADDHH the 10 Nov rule (after a low that holds the EMA21 / 30-wk SMA, trade above the highest high since entry)
The add is sold with the trade (same system exit). Per add: return, win, R (risk to EMA21 for 9/21, 30-week SMA for Momentum).
Portfolio: 10 slots of 10%; an add puts another 5% in the same stock if total money in use stays <= 100%. Periods: last 2y, 2021+,
2007+. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402

TL.KEEP_OPEN = True
BUF = 0.0015
K = 5


def adds_for(x, t):
    o, h, l, c = (x[k].to_numpy(float) for k in "OHLC"); D = x.index; n = len(c)
    i0 = int(D.searchsorted(t["d"])); i1 = min(int(D.searchsorted(t["dx"])), n - 1)
    if i1 - i0 < 15:
        return {}
    e21 = x.C.ewm(span=21, adjust=False).mean().to_numpy(float)
    wk = x.C.resample("W-FRI").last(); s30 = wk.rolling(30).mean().reindex(D, method="ffill").to_numpy(float)
    stopref = e21 if t["sys"] == "tf" else s30
    xp = t["x"]; out = {}

    def rec(name, j, px):
        if name in out or j >= i1:
            return
        rk = (px - stopref[j]) / px if stopref[j] == stopref[j] and stopref[j] < px else np.nan
        r = xp / px - 1 - AC.COST
        out[name] = dict(da=D[j], pa=px, ra=r, R=(r / rk) if rk and rk > 0.005 else np.nan)

    sh = []                       # confirmed swing highs: (index, price)
    lvl1 = lvl2 = None; pend2c = None
    armed = False; hh = h[i0]; pe21 = None
    for j in range(i0 + 1, i1):
        # 2 Dec 2026 (Amritpal: "add near 21 ema"): a pullback that tests and holds the daily EMA 21 (low within 1%, close at or above)
        #   E21C buy that day's close; E21B buy the next 3 days above that day's high + 0.15% (the bounce)
        if pe21 is not None and "E21B" not in out:
            if j <= pe21[1] and h[j] > pe21[0]:
                rec("E21B", j, max(o[j], pe21[0])); pe21 = None
            elif j > pe21[1]:
                pe21 = None
        if j - i0 >= 5 and l[j] <= e21[j] * 1.01 and c[j] >= e21[j]:
            rec("E21C", j, c[j])
            if pe21 is None and "E21B" not in out:
                pe21 = (h[j] * (1 + BUF), j + 3)
        # ADDHH (10 Nov rule): armed by a low that tests and holds the EMA21 / 30-week SMA, then a trade above the highest high since entry
        if armed and h[j] > hh * (1 + BUF):
            rec("ADDHH", j, max(o[j], hh * (1 + BUF)))
        if c[j] >= stopref[j] and l[j] <= stopref[j] * (1.01 if t["sys"] == "tf" else 1.03):
            armed = True
        hh = max(hh, h[j])
        if lvl1 is not None and h[j] > lvl1 * (1 + BUF):
            rec("ADD1", j, max(o[j], lvl1 * (1 + BUF))); lvl1 = None
        if lvl2 is not None:
            if h[j] > lvl2 * (1 + BUF):
                rec("ADD2", j, max(o[j], lvl2 * (1 + BUF)))
            if pend2c is not None and j == pend2c[1] and h[j] > pend2c[0]:
                rec("ADD2C", j, max(o[j], pend2c[0]))
            pend2c = (h[j] * (1 + BUF), j + 1) if c[j] > lvl2 else None
        # a swing high is confirmed today: the high 5 days ago is above the 5 before and the 5 after
        s_ = j - K
        if s_ > i0 and h[s_] >= h[s_ - K:j + 1].max():
            new = h[s_]; crossed_since = h[s_ + 1:j + 1].max() if j > s_ else 0
            if lvl2 is None and "ADD2" not in out:
                for pi, pv in reversed(sh):
                    if 0.97 * pv <= new <= 1.02 * pv and c[pi + 1:s_ + 1].max() <= pv:
                        L = max(pv, new)
                        if crossed_since <= L * (1 + BUF):
                            lvl2 = L
                        break
            if "ADD1" not in out and crossed_since <= new * (1 + BUF):
                lvl1 = new
            sh.append((s_, new))
    for k in ("ADD2", "E21B"):                    # either rule, whichever comes first (still one add per trade)
        if k in out and ("EITHER" not in out or out[k]["da"] < out["EITHER"]["da"]):
            out["EITHER"] = out[k]
    return out


def book(T, A, name, a):
    """10 slots x 10%; adds 5% more in the same stock while money in use <= 100%. Realised at exit (like ath_confirm_test.port)."""
    ev = []
    for r in T.itertuples():
        ev.append((r.d, 0, r.Index))
        if name and r.Index in A and name in A[r.Index] and A[r.Index][name]["da"] >= a:
            ev.append((A[r.Index][name]["da"], 1, r.Index))
    ev.sort(key=lambda e: (e[0], e[1]))
    eq = 1.0; peak = 1.0; mdd = 0.0; op = []; used = 0.0; nb = 0; nadd = 0
    held = set()
    for d, kind, i in ev:
        for p in sorted([p for p in op if p[0] <= d]):
            eq += p[1]; used -= p[2]; peak = max(peak, eq); mdd = min(mdd, eq / peak - 1)
            if p[3] == 0:
                held.discard(p[4])
        op = [p for p in op if p[0] > d]
        r = T.loc[i]
        if kind == 0 and r.d >= a and sum(1 for p in op if p[3] == 0) < 10 and used + 0.1 <= 1.0001:
            op.append((r.dx, 0.1 * eq * r.ret, 0.1, 0, i)); used += 0.1; held.add(i); nb += 1
        elif kind == 1 and i in held and used + 0.05 <= 1.0001:
            ad = A[i][name]; op.append((r.dx, 0.05 * eq * ad["ra"], 0.05, 1, i)); used += 0.05; nadd += 1
    for p in sorted(op):
        eq += p[1]; peak = max(peak, eq); mdd = min(mdd, eq / peak - 1)
    Z = T[T.d >= a]; yrs = max((Z.dx.max() - Z.d.min()).days / 365.25, 1)
    return (max(eq, 1e-9) ** (1 / yrs) - 1) * 100, mdd * 100, nadd


def main():
    nif = yf.download(AC.BENCH, start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load(); TL.MINV, TL.COST = AC.MINV, AC.COST
    T = []; A = {}
    for s, x in P.items():
        try:
            tt = TL.trades_for(s, x, reg, "live")
        except Exception:  # noqa: BLE001
            continue
        for t in tt:
            if not ((t["sys"] == "tf" and t["v"] == "B") or (t["sys"] == "mom" and t["v"] == "C")) or t["d"] < pd.Timestamp("2007-01-01"):
                continue
            k = len(T); T.append(t)
            try:
                a = adds_for(x, t)
            except Exception as ex:  # noqa: BLE001
                print("err", s, ex); a = {}
            if a:
                A[k] = a
    T = pd.DataFrame(T)
    print(f"R| trades {len(T)} ({(T.sys == 'mom').sum()} Momentum, {(T.sys == 'tf').sum()} Cup 9/21)", flush=True)
    NM = dict(ADD2="2nd attempt, trade above", ADD2C="2nd attempt, close above + next day", ADD1="1st cross of any swing high",
              ADDHH="10 Nov rule (hold EMA21/SMA30, new high)")
    last = T.dx.max()
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2021-01-01"), "2021+"), (pd.Timestamp("2007-01-01"), "2007+")):
        print(f"R| ===== {lab}", flush=True)
        for sysn, m in (("both", T.index == T.index), ("Cup 9/21", (T.sys == "tf").values), ("Momentum", (T.sys == "mom").values)):
            Ts = T[m]
            Z = Ts[Ts.d >= a]
            if len(Z) < 5:
                continue
            cg, dd, _ = book(Ts, A, None, a)
            print(f"R|   {sysn:8} no adds{'':34} | trades {len(Z)} | 10 slots {cg:+6.1f}%/yr worst fall {dd:6.1f}%", flush=True)
            for nm in ("ADD2", "ADD2C", "ADD1", "ADDHH"):
                rows = [A[i][nm] for i in Ts.index if i in A and nm in A[i] and A[i][nm]["da"] >= a]
                if len(rows) < 3:
                    print(f"R|   {sysn:8} {NM[nm]:40} n {len(rows)}", flush=True); continue
                R = pd.DataFrame(rows); cg2, dd2, na = book(Ts, A, nm, a)
                print(f"R|   {sysn:8} {NM[nm]:40} | adds {len(R)} ({len(R) / len(Z) * 100:.0f}% of trades) avg {R.ra.mean() * 100:+6.1f}% median {R.ra.median() * 100:+5.1f}% "
                      f"win {(R.ra > 0).mean() * 100:3.0f}% avg R {R.R.mean():+.2f} | with adds {cg2:+6.1f}%/yr worst fall {dd2:6.1f}% ({na} adds taken)", flush=True)
    # examples: recent second-attempt adds
    rows = sorted([(A[i]["ADD2"]["da"], T.loc[i].sym, T.loc[i].sys, T.loc[i].d, A[i]["ADD2"]["pa"], A[i]["ADD2"]["ra"]) for i in A if "ADD2" in A[i]], reverse=True)[:15]
    for da, s, sy, d, pa, ra in rows:
        print(f"R| example {s} ({sy}, entry {d.date()}): add {da.date()} at {pa:.1f}, add return to exit/now {ra * 100:+.1f}%", flush=True)


if __name__ == "__main__":
    main()
