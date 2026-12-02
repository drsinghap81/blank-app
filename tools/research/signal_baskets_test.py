"""Baskets of the app's own picks that ALSO break out as a basket (2 Dec 2026, Amritpal: "I wanted a basket created out of best stocks
as per our app systems and still that created basket meets 9/21 and momentum monthly ath cup breakout" -> "Yes and you can increase
number of stocks if you want").

Stock signals: the live routes (tf921_long_base_test.trades_for 'live': Momentum close-confirm on 24+ month bases, Cup 9/21 wick entry
on 12-23 month bases), full NSE 2007-26, 0.4% costs. A stock is "in the systems" on a day when one of these trades is open.
Each month-end t, per NSE industry (group_pulse.json) and per Nifty theme (themes.csv) - today's lists - the group's stocks in the
systems (at least K) make a FIXED basket (capped at N, strongest 6-month return first), drawn like a TradingView formula: each stock /
its close at t, averaged x 100. The basket qualifies at t when, on its own line up to t:
  - the month just closed is a monthly close above the basket's old all-time-high close, the old ATH month 12+ months back (the cup);
  - daily EMA 9 > EMA 21, and the last week closed above a rising 30-week SMA.
Then the basket is bought at the next close and exited like the stock systems: base 24+ -> weekly close below the 30-week SMA;
12-23 -> daily close with EMA 9 < EMA 21 (sold next close). 0.4% round trip. One open trade per group.
Compared with: (a) the same months/groups WITHOUT the basket check (buy the in-system basket anyway, same exits),
(b) the live stock systems on their own (10 slots). Pools of 5 / 10 slots. Periods: last 2 years, 2019+, 2010+. Prints R| lines."""
import json
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402
from rule_baskets_test import port  # noqa: E402

TL.KEEP_OPEN = True


def main():
    nif = yf.download("^NSEI", start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load()
    TL.MINV, TL.COST = AC.MINV, AC.COST
    S = []
    for s, x in P.items():
        try:
            S += TL.trades_for(s, x, reg, "live")
        except Exception:  # noqa: BLE001
            pass
    S = pd.DataFrame(S); S = S[((S.sys == "tf") & (S.v == "B")) | ((S.sys == "mom") & (S.v == "C"))].copy()
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); C = C[C.index >= "2005-01-01"]
    LK = C / C.shift(126) - 1
    me = list(C.groupby(C.index.to_period("M")).tail(1).index)
    G = json.load(open("data/scan/group_pulse.json"))
    GR = {("ind", r["basic"]): {m["symbol"] for m in r["members"]} for r in G["nse"]["rows"]}
    th = pd.read_csv("data/universe/themes.csv")
    GR.update({("theme", k): set(g.Symbol) for k, g in th.groupby("Theme")})
    print(f"R| stock signals {len(S)}; groups {len(GR)}", flush=True)

    def line_state(mem, t):
        x = C[mem].loc[:t].ffill(limit=5).dropna()
        if len(x) < 400:
            return None
        lv = (x / x.iloc[-1]).mean(axis=1) * 100
        mc = lv.resample("ME").last()
        if mc.index[-1].to_period("M") != t.to_period("M") or len(mc) < 14:
            return None
        prev = mc.iloc[:-1]; am = int(np.argmax(prev.values)); base = len(prev) - am
        e9, e21 = lv.ewm(span=9, adjust=False).mean(), lv.ewm(span=21, adjust=False).mean()
        wk = lv.resample("W-FRI").last(); s30 = wk.rolling(30).mean()
        up = bool(wk.iloc[-1] > s30.iloc[-1] and s30.iloc[-1] > s30.iloc[-5]) if len(wk) > 35 else False
        brk = bool(mc.iloc[-1] > prev.iloc[am] and base >= 12)
        return dict(ok=brk and bool(e9.iloc[-1] > e21.iloc[-1]) and up, base=base, brk=brk)

    def forward(mem, t, base):
        """buy at the next close after t, exit by the system for this base"""
        x = C[mem].ffill(limit=5).dropna()
        if t not in x.index:
            return None
        lv = (x / x.loc[t]).mean(axis=1)
        fut = lv[lv.index > t]
        if len(fut) < 2:
            return None
        d0 = fut.index[0]; e = fut.iloc[0]
        if base >= 24:
            wk = lv.resample("W-FRI").last(); s30 = wk.rolling(30).mean()
            br = wk[(wk.index > d0) & (wk < s30)]
            dx = fut.index[fut.index.searchsorted(br.index[0], side="right")] if len(br) and fut.index.searchsorted(br.index[0], side="right") < len(fut) else None
        else:
            e9, e21 = lv.ewm(span=9, adjust=False).mean(), lv.ewm(span=21, adjust=False).mean()
            dn = fut.index[(fut.index > d0) & (e9.reindex(fut.index) < e21.reindex(fut.index))]
            dx = fut.index[fut.index.searchsorted(dn[0], side="right")] if len(dn) and fut.index.searchsorted(dn[0], side="right") < len(fut) else None
        op = dx is None
        dx = dx or fut.index[-1]
        return dict(d=d0, dx=dx, ret=lv.loc[dx] / e - 1 - 0.004, open=op)

    out = {}
    for K, N in ((3, 5), (3, 10), (3, 20), (5, 10), (5, 20)):
        for kind in ("ind", "theme"):
            with_chk, no_chk = [], []
            busy_a, busy_b = {}, {}
            for t in me:
                if t < pd.Timestamp("2009-01-01"):
                    continue
                open_now = set(S[(S.d <= t) & (S.dx > t)].sym)
                if len(open_now) < K:
                    continue
                for (k_, g), mem_all in GR.items():
                    if k_ != kind:
                        continue
                    mem = [s for s in mem_all & open_now if s in C.columns]
                    if len(mem) < K:
                        continue
                    mem = list(LK.loc[t, mem].sort_values(ascending=False).head(N).index)
                    for busy, store, chk in ((busy_a, with_chk, True), (busy_b, no_chk, False)):
                        if busy.get(g) and busy[g] > t:
                            continue
                        st = line_state(mem, t)
                        if st is None or (chk and not st["ok"]):
                            continue
                        f = forward(mem, t, st["base"] if chk else 24)
                        if f is None:
                            continue
                        busy[g] = f["dx"]
                        store.append(dict(sym=g, n=len(mem), base=st["base"], **f))
            out[(K, N, kind)] = (pd.DataFrame(with_chk), pd.DataFrame(no_chk))
            a, b = out[(K, N, kind)]
            print(f"R| {kind:5} min {K} stocks, up to {N}: basket also breaks out {len(a)} trades | without the basket check {len(b)}", flush=True)
    last = C.index[-1]
    for a_, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2019-01-01"), "2019+"), (pd.Timestamp("2010-01-01"), "2010+")):
        print(f"R| ===== {lab}", flush=True)
        for (K, N, kind), (A, B) in out.items():
            cells = []
            for nm, X in (("basket breaks out", A), ("no basket check", B)):
                X = X[X.d >= a_] if len(X) else X
                if len(X) < 3:
                    cells.append(f"{nm}: n {len(X)}"); continue
                c5, d5 = port(X, 5); c10, d10 = port(X, 10)
                cells.append(f"{nm}: n {len(X)} avg {X.ret.mean() * 100:+.1f}% win {(X.ret > 0).mean() * 100:.0f}% | 5 slots {c5:+.1f}% {d5:.0f}% | 10 slots {c10:+.1f}% {d10:.0f}%")
            print(f"R|   {kind:5} K{K} N{N:2} | " + " || ".join(cells), flush=True)
        Z = S[S.d >= a_]
        cg, dd = AC.port(Z)
        print(f"R|   LIVE stock systems: n {len(Z)} avg {Z.ret.mean() * 100:+.1f}% | 10 slots {cg:+.1f}%/yr {dd:.0f}%", flush=True)
    # what qualifies now
    t = me[-1] if me[-1] == C.index[-1] else C.index[-1]
    open_now = set(S[S.open | (S.dx > t)].sym)
    for kind in ("ind", "theme"):
        for (k_, g), mem_all in GR.items():
            if k_ != kind:
                continue
            mem = [s for s in mem_all & open_now if s in C.columns]
            if len(mem) >= 3:
                mem = list(LK.loc[t, mem].sort_values(ascending=False).head(10).index)
                st = line_state(mem, me[-2] if me[-1] != C.index[-1] else t)
                print(f"R| now {kind} {g}: {len(mem)} stocks in the systems {mem} | basket at the last month-end: {st}", flush=True)


if __name__ == "__main__":
    main()
