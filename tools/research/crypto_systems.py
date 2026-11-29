"""The app's stock systems on a basket of coins (29 Nov 2026, Amritpal: "Can some coin be bought on trend 9/21 or momentum etc as per our
app system"). Daily Binance USDT spot candles (data-api.binance.vision klines), ~60 large coins incl. some that collapsed or were
delisted / renamed (LUNA, FTT, MATIC) to cut survivorship bias. Liquidity: 20-day average traded value >= US$5 m.
Systems (as the stock rules in tools/ath_scan.py / trade_plan.py, on daily data, 24/7 calendar):
  MOM  Momentum: ATH month = the completed month with the highest monthly CLOSE; base = months since it >= 24; the last completed week
       closes above a RISING 30-week SMA; a daily close above the ATH-month HIGH -> buy next open. Exit: weekly close below the 30-week
       SMA -> next open. (A month closing above the old ATH close becomes the new ATH month, base 0.)
  TF   Trend 9/21 (cup): same breakout with a 12-23 month base; exit: daily close with EMA9 < EMA21 -> next open.
  T921 9/21 on any trending coin: EMA9 crosses above EMA21 while the close is above a rising 30-week SMA -> buy next open;
       stop = 5-day low (intraday); exit when Supertrend(10, 3) turns red (close below it) -> next open.
Costs 0.3% a round trip (exchange fee + alt-coin slippage). Long only (spot). 10-slot equal-weight portfolio (ema_band_ath.portfolio:
first-come, most liquid first), equity on closed trades. Compared with holding BTC and an equal-weight basket of all coins.
Periods: whole (2019 ->), 2023-26, 2025-26. Prints R| lines."""
import json
import os
import sys
import time
import urllib.request

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ema_band_ath as E  # noqa: E402

COINS = ("BTC ETH BNB SOL XRP ADA DOGE TRX AVAX LINK DOT MATIC POL LTC BCH ATOM UNI XLM ETC FIL ICP NEAR APT ARB OP INJ SUI SEI TIA AAVE "
         "MKR RUNE SAND MANA AXS GALA FTM HBAR VET ALGO EGLD THETA XTZ EOS NEO CHZ CRV SNX COMP LDO PEPE SHIB WIF FET RENDER GRT IMX "
         "STX TON ENA ORDI LUNA FTT KSM ZEC DASH").split()
COST, MINV, START = 0.003, 5e6, pd.Timestamp("2019-01-01")


def load(sym):
    rows = []; t = 1483228800000                                    # 2017-01-01
    while True:
        u = f"https://data-api.binance.vision/api/v3/klines?symbol={sym}USDT&interval=1d&startTime={t}&limit=1000"
        try:
            j = json.load(urllib.request.urlopen(u, timeout=30))
        except Exception as ex:  # noqa: BLE001
            print(f"R| {sym}: {str(ex)[:50]}", flush=True); break
        if not j:
            break
        rows += j; t = j[-1][0] + 86400000
        if len(j) < 1000:
            break
        time.sleep(0.2)
    if len(rows) < 400:
        return None
    x = pd.DataFrame([(r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])) for r in rows], columns=["t", "O", "H", "L", "C", "VAL"])
    x.index = pd.to_datetime(x.t, unit="ms"); x = x.drop(columns="t")
    x = x[~x.index.duplicated()].sort_index()
    if sym == "LUNA":                      # old Terra collapsed in May 2022; Binance's later LUNAUSDT is a different coin (Terra 2.0)
        x = x[x.index < "2022-06-01"]
    return x[x.index < pd.Timestamp.utcnow().tz_localize(None).normalize()]


def supertrend_red(h, l, c, n=10, m=3.0):
    pc = np.r_[c[0], c[:-1]]; tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    atr = pd.Series(tr).ewm(alpha=1 / n, adjust=False).mean().to_numpy()
    hl2 = (h + l) / 2; ub = hl2 + m * atr; lb = hl2 - m * atr
    fu, fl = ub.copy(), lb.copy(); up = np.ones(len(c), bool)
    for i in range(1, len(c)):
        fu[i] = ub[i] if (ub[i] < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lb[i] if (lb[i] > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
        up[i] = (c[i] > fu[i - 1]) if not up[i - 1] else not (c[i] < fl[i - 1])
    return ~up


def systems(sym, x):
    o, h, l, c = (x[k].to_numpy(float) for k in ("O", "H", "L", "C")); D = x.index; n = len(c)
    val = x.VAL.rolling(20).mean().to_numpy()
    wk = x.C.resample("W-SUN").last(); s30 = wk.rolling(30).mean()
    wk_ok = ((wk > s30) & (s30 > s30.shift(4))).to_numpy(); wk_below = (wk < s30).to_numpy()
    wi = np.searchsorted(wk.index.values, D.values, side="left") - 1          # last completed week before this day
    mon = x.resample("ME").agg({"H": "max", "C": "last"})
    mi = np.searchsorted(mon.index.values, D.values, side="left")              # this day's (running) month
    mc, mh = mon.C.to_numpy(), mon.H.to_numpy()
    e9 = x.C.ewm(span=9, adjust=False).mean().to_numpy(); e21 = x.C.ewm(span=21, adjust=False).mean().to_numpy()
    red = supertrend_red(h, l, c); lo5 = x.L.rolling(5).min().to_numpy()
    out = []
    # ---- MOM / TF: monthly ATH breakouts
    for nm, bmin, bmax in (("MOM", 24, 999), ("TF", 12, 23)):
        pos = None; used = set()
        for i in range(30, n - 1):
            k = mi[i]
            if pos is not None:
                ex = False
                if nm == "MOM":
                    w = wi[i]
                    ex = D[i].weekday() == 6 and w + 1 < len(wk_below) and wk_below[w + 1]     # Sunday = week close
                else:
                    ex = e9[i] < e21[i]
                if ex:
                    out.append((nm, sym, pos[0], pos[1], pos[2], D[i + 1], o[i + 1] / pos[1] - 1 - COST)); pos = None
                continue
            if k < 2 or D[i] < START or not val[i] >= MINV:
                continue
            a = int(np.argmax(mc[:k])); base = k - a
            if not (bmin <= base <= bmax) or a in used:
                continue
            w = wi[i]
            if w < 0 or not wk_ok[w]:
                continue
            if c[i] > mh[a]:
                used.add(a); pos = (D[i + 1], o[i + 1], val[i])
        if pos is not None:
            out.append((nm, sym, pos[0], pos[1], pos[2], None, c[-1] / pos[1] - 1))
    # ---- T921: 9/21 cross on a trending coin, Supertrend exit, 5-day-low stop
    pos = None
    for i in range(30, n - 1):
        if pos is not None:
            if l[i] <= pos[3]:
                px = min(o[i], pos[3]); out.append(("T921", sym, pos[0], pos[1], pos[2], D[i], px / pos[1] - 1 - COST)); pos = None; continue
            if red[i]:
                out.append(("T921", sym, pos[0], pos[1], pos[2], D[i + 1], o[i + 1] / pos[1] - 1 - COST)); pos = None
            continue
        if D[i] < START or not val[i] >= MINV:
            continue
        w = wi[i]
        if e9[i - 1] <= e21[i - 1] and e9[i] > e21[i] and w >= 0 and wk_ok[w] and not red[i]:
            pos = (D[i + 1], o[i + 1], val[i], lo5[i])
    if pos is not None:
        out.append(("T921", sym, pos[0], pos[1], pos[2], None, c[-1] / pos[1] - 1))
    return out


def main():
    data = {}
    for s in COINS:
        x = load(s)
        if x is not None:
            data[s] = x
    print(f"R| loaded {len(data)} coins: {' '.join(data)}", flush=True)
    rows = []
    for s, x in data.items():
        rows += systems(s, x)
    A = pd.DataFrame(rows, columns=["sys", "sym", "ed", "entry", "val", "xd", "ret"])
    end = max(x.index[-1] for x in data.values())
    btc = data["BTC"].C
    for a, lab in ((START, "2019-26"), (pd.Timestamp("2023-01-01"), "2023-26"), (pd.Timestamp("2025-01-01"), "2025-26")):
        yrs = (end - a).days / 365.25
        bh = (btc.iloc[-1] / btc[btc.index >= a].iloc[0]) ** (1 / yrs) - 1
        ew = np.mean([x.C.iloc[-1] / x.C[x.index >= a].iloc[0] for x in data.values()
                      if (x.index <= a + pd.Timedelta(days=7)).any() and (x.index >= a).any()])     # coins trading at the start (dead ones count)
        print(f"R| ===== {lab}: hold BTC {bh * 100:+.1f}%/yr; equal-weight coin basket {((ew) ** (1 / yrs) - 1) * 100:+.1f}%/yr", flush=True)
        for nm in ("MOM", "TF", "T921"):
            Z = A[(A.sys == nm) & (A.ed >= a)].copy()
            closed = Z[Z.xd.notna()].copy()
            op = Z[Z.xd.isna()]
            if not len(closed):
                print(f"R|   {nm}: no closed trades", flush=True); continue
            closed["near"] = 0.0
            E.START = a
            cg, dd, nt = E.portfolio(closed[["sym", "ed", "entry", "near", "val", "xd", "ret"]].reset_index(drop=True))
            r = closed.ret
            print(f"R|   {nm:4}: {len(closed):4} closed trades, won {(r > 0).mean() * 100:3.0f}%, avg {r.mean() * 100:+6.1f}%, median {r.median() * 100:+5.1f}% "
                  f"| 10-slot CAGR {cg:+6.1f}%  worst fall {dd:6.1f}% | open now {len(op)}: " + ", ".join(f"{t.sym} {t.ret * 100:+.0f}%" for t in op.itertuples()), flush=True)
            if lab == "2019-26":
                yr = closed.groupby(closed.xd.dt.year).ret.agg(["mean", "count"])
                print("R|     by exit year: " + " ".join(f"{y}:{m * 100:+.0f}%({n})" for y, (m, n) in yr.iterrows()), flush=True)


if __name__ == "__main__":
    main()
