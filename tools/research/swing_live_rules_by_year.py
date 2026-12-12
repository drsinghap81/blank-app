"""13 Dec 2026 (Amritpal: "Yes check" - why the Weekly cup paper record of the last 12 months is -9.7% a trade, 21% won).
Runs the LIVE code (tools/swing_systems.eval_stock, the same function the nightly scan uses) over 10 years instead of 12 months,
on the NSE list (yfinance, today's names), and prints per signal year: trades, win %, average and median % a trade, average
stop distance. If the live rules make money in 2017-25 and lose only in 2026, the -9.7% is the market; if every year is poor,
the live code does not match the backtest (15.6%/yr) and needs fixing."""
import os, sys
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
import swing_systems as SW  # noqa: E402

X = AC.load(); rows = []
for s, x in X.items():
    d = x.rename(columns={"O": "Open", "H": "High", "L": "Low", "C": "Close", "V": "Volume"})
    try:
        out = SW.eval_stock(d, months=120)
    except Exception as e:  # noqa: BLE001
        continue
    for k, L in out.items():
        for r in L:
            if r.get("entry") is not None:
                rows.append(dict(sym=s, sys=k, y=r["signal"][:4], sig=r["signal"], ret=r.get("ret"), st=r["status"],
                                 risk=(1 - r["stop"] / r["entry"]) * 100, why=r.get("why") or ""))
T = pd.DataFrame(rows); print("R| trades", len(T))
for k in ("wk", "dc", "tl", "l2"):
    S = T[T.sys == k]
    if S.empty:
        print(f"R| {k}: none"); continue
    for y, g in S.groupby("y"):
        print(f"R| {k} {y}: {len(g):4d} trades  won {100 * (g.ret > 0).mean():3.0f}%  avg {g.ret.mean():+6.2f}%  median {g.ret.median():+6.2f}%  "
              f"stop dist {g.risk.mean():4.1f}%  stopped {100 * (g.why == 'stop').mean():3.0f}%")
    last = S[S.sig >= str((pd.Timestamp.today() - pd.DateOffset(months=12)).date())]
    print(f"R| {k} last 12m: {len(last)} trades won {100 * (last.ret > 0).mean():.0f}% avg {last.ret.mean():+.2f}%")
    print(f"R| {k} ALL: {len(S)} trades won {100 * (S.ret > 0).mean():.0f}% avg {S.ret.mean():+.2f}% median {S.ret.median():+.2f}%")
