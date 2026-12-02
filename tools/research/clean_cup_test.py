"""Perfect long-term cups and cup-with-handle as filters on Momentum + Cup 9/21 (2 Dec 2026, Amritpal on the Metal basket bought
after the line had already poked above its old high: "yes I need perfect cups long term or a cup and handle").

Trades: the live routes (tf921_long_base_test.trades_for 'live': base 12-23 months -> Cup 9/21 wick entry, 24+ -> Momentum close
entry), full NSE 2007-26, 0.4% costs, open trades marked at the last close. For each trade, from daily data:
  ATH month = the completed month with the highest close before the entry month; trigger = that month's high;
  signal day = the first close above the trigger after the ATH month (the breakout); base = ATH-month end -> signal day.
  clean  : no intraday high above the trigger anywhere in the base (no poke above the old high before the breakout)
  shape  : cup depth (lowest low in the base vs the trigger) 15-60%, and the low sits in the middle of the base (20-80% of its length)
  handle : in the 60 sessions before the breakout the price came back to >= 90% of the trigger, then pulled back 4-15% over
           5-50 sessions, the pullback staying in the upper half of the cup, and broke out from there
Versions: live / clean / clean + shape / clean + shape + handle / handle only (any shape) - per system and both together.
Per trade and a 10-slot portfolio (ath_confirm_test.port); periods last 2 years, 2021+, 2007+. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402

TL.KEEP_OPEN = True


def features(x, d):
    """cup features for a trade entered on day d (all from data before d)"""
    m = x.resample("ME").agg({"H": "max", "C": "last"})
    past = m[m.index < pd.Timestamp(d.year, d.month, 1)]
    if len(past) < 13:
        return None
    am = past.C.idxmax(); trig = float(past.loc[am, "H"])
    w = x[(x.index > am) & (x.index < d)]
    if len(w) < 30:
        return None
    above = w.index[w.C > trig]
    sig = above[0] if len(above) else w.index[-1]
    b = w[w.index < sig]
    if len(b) < 20:
        return None
    poke = bool((b.H > trig * 1.001).any())
    lo = float(b.L.min()); depth = 1 - lo / trig
    pos = (b.L.values.argmin()) / max(1, len(b) - 1)
    # handle
    t = b.iloc[-60:]; hnd = False
    if len(t) >= 10:
        z = t.iloc[:-3] if len(t) > 13 else t
        rh_i = int(np.argmax(z.H.values)); rh = float(z.H.values[rh_i])
        after = t.iloc[rh_i + 1:]
        if rh >= 0.90 * trig and len(after) >= 5 and len(after) <= 50:
            hl = float(after.L.min()); hd = 1 - hl / rh
            hnd = 0.04 <= hd <= 0.15 and hl > trig - (trig - lo) / 2
    return dict(clean=not poke, depth=depth, pos=pos, shape=(0.15 <= depth <= 0.60 and 0.2 <= pos <= 0.8), handle=hnd)


def main():
    nif = yf.download("^NSEI", start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load(); rows = []
    TL.MINV, TL.COST = AC.MINV, AC.COST
    for s, x in P.items():
        try:
            T = TL.trades_for(s, x, reg, "live")
        except Exception:  # noqa: BLE001
            continue
        for t in T:
            if not ((t["sys"] == "tf" and t["v"] == "B") or (t["sys"] == "mom" and t["v"] == "C")) or t["d"] < pd.Timestamp("2007-01-01"):
                continue
            try:
                f = features(x, t["d"])
            except Exception:  # noqa: BLE001
                f = None
            if f:
                rows.append({**t, **f})
    T = pd.DataFrame(rows)
    print(f"R| trades with cup features: {len(T)} ({(T.sys == 'mom').sum()} Momentum, {(T.sys == 'tf').sum()} 9/21); clean {T.clean.mean() * 100:.0f}%, "
          f"clean+shape {(T.clean & T.shape).mean() * 100:.0f}%, handle {T.handle.mean() * 100:.0f}%, clean+shape+handle {(T.clean & T.shape & T.handle).mean() * 100:.0f}%", flush=True)
    V = [("live (all)", lambda Z: Z), ("clean (no poke above old high)", lambda Z: Z[Z.clean]),
         ("clean + cup shape", lambda Z: Z[Z.clean & Z.shape]), ("clean + shape + handle", lambda Z: Z[Z.clean & Z.shape & Z.handle]),
         ("handle (any shape)", lambda Z: Z[Z.handle]), ("NOT clean (poked first)", lambda Z: Z[~Z.clean])]
    last = T.dx.max()
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2021-01-01"), "2021+"), (pd.Timestamp("2007-01-01"), "2007+")):
        print(f"R| ===== {lab}", flush=True)
        for sysn, Z0 in (("both", T), ("Momentum", T[T.sys == "mom"]), ("Cup 9/21", T[T.sys == "tf"])):
            Z0 = Z0[Z0.d >= a]
            for nm, fn in V:
                Z = fn(Z0)
                if len(Z) < 5:
                    print(f"R|   {sysn:8} {nm:32} n {len(Z)}", flush=True); continue
                cg, dd = AC.port(Z)
                print(f"R|   {sysn:8} {nm:32} n {len(Z):4} | avg {Z.ret.mean() * 100:+6.2f}% median {Z.ret.median() * 100:+5.1f}% win {(Z.ret > 0).mean() * 100:3.0f}% "
                      f"| 10-slot {cg:+6.1f}%/yr worst fall {dd:6.1f}%", flush=True)


if __name__ == "__main__":
    main()
