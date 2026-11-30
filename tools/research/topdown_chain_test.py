"""Top-down rotation chain on the live systems' trades (1 Dec 2026, Amritpal: "Do a pilot first probably from where you started the
quadrant line charts till now").

Trades: the live Momentum (close confirm, variant C) and Cup 9/21 (wick close, variant B) entries from ath_confirm_test.trades_for,
full NSE list, 0.4% costs; trades still open are marked at the last close (KEEP_OPEN). Period: entries from START (default 1 Jun 2026,
the start of the app's line charts) to now.
At each entry, with the LAST COMPLETED WEEK before the fill (what the app showed that night):
  sector quadrant = the tracker sector index vs Nifty 50 (weekly RS-ratio 10-week avg, momentum 3-week avg - tools/sector_rrg.py)
  stock quadrant  = the stock vs that sector index (same formulas, tools/rotation_stocks.py)
  PICK = some tracker sector containing the stock is Leading/Improving AND the stock is Leading/Improving vs it (the app's rule).
Membership = today's approximate Nifty 500 sets (tools/sector_weights.py nse_members): survivorship bias; stocks outside them = "no sector".
Reports per system and all: n, average trade, vs Nifty 50 over the same days, % up, % beating the Nifty; and an equal-weight daily
basket of open trades (pick vs not pick). Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
from sector_rrg import NAMES  # noqa: E402
from sector_weights import nse_members  # noqa: E402

AC.KEEP_OPEN = True
START = pd.Timestamp(os.environ.get("START") or "2026-06-01")
GOOD = ("Leading", "Improving")


def quads(W, B):
    rs = 100 * W.div(B, axis=0); ratio = 100 * rs / rs.rolling(10).mean(); mom = (100 * ratio / ratio.shift(1)).rolling(3).mean()
    q = np.where((ratio >= 100) & (mom >= 100), "Leading", np.where(ratio >= 100, "Weakening", np.where(mom < 100, "Lagging", "Improving")))
    q = pd.DataFrame(q, index=W.index, columns=W.columns).where(ratio.notna() & mom.notna())
    return q


def at(Q, col, d):
    i = Q.index.searchsorted(d, side="left") - 1          # last Friday strictly before the fill day
    return Q[col].iloc[i] if i >= 0 and col in Q.columns else None


def main():
    I = pd.read_csv("data/scan/index_ohlcv.csv.gz", parse_dates=["Date"]).pivot_table(index="Date", columns="INDEX", values="Close").sort_index()
    nifty = I["NIFTY 50"].ffill(); IW = I.resample("W-FRI").last(); NW = IW["NIFTY 50"]
    secs = [k for k in NAMES if k in IW.columns]
    SQ = quads(IW[secs], NW)                               # sector quadrants vs Nifty 50
    M, _mc, _u = nse_members(); inv = {v: k for k, v in NAMES.items()}
    P = AC.load(); reg = {}
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index()
    CW = C.resample("W-FRI").last()
    STQ = {}                                              # sector -> stock-vs-sector quadrants
    for nm, mem in M.items():
        ix = inv.get(nm)
        cols = [s for s in mem if s in CW.columns]
        if ix in IW.columns and cols:
            STQ[nm] = quads(CW[cols], IW[ix].reindex(CW.index).ffill())
    T = []
    for s, x in P.items():
        try:
            T += AC.trades_for(s, x, reg)
        except Exception as e:  # noqa: BLE001
            print("err", s, e)
    T = pd.DataFrame(T)
    T = T[(T.d >= START) & (((T.sys == "tf") & (T.v == "B")) | ((T.sys == "mom") & (T.v == "C")))].copy().reset_index(drop=True)
    print(f"R| trades from {START.date()}: {len(T)} (open {int(T.open.sum())}), last day {C.index[-1].date()}", flush=True)
    grp, why = [], []
    for r in T.itertuples():
        ins = [nm for nm, mem in M.items() if r.sym in mem and nm in STQ]
        if not ins:
            grp.append("no sector"); why.append(""); continue
        hit = [(nm, at(SQ, inv[nm], r.d), at(STQ[nm], r.sym, r.d)) for nm in ins]
        ok = [h for h in hit if h[1] in GOOD and h[2] in GOOD]
        grp.append("pick" if ok else "not pick"); why.append(f"{ok[0][0]} {ok[0][1][:4]}>{ok[0][2][:4]}" if ok else "")
    T["grp"] = grp; T["why"] = why
    nf = nifty.reindex(C.index).ffill()
    T["nret"] = [nf.asof(dx) / nf.asof(d - pd.Timedelta(days=1)) - 1 for d, dx in zip(T.d, T.dx)]
    T["vs"] = T.ret - T.nret
    for sysn, Z in (("all", T), ("Momentum", T[T.sys == "mom"]), ("Cup 9/21", T[T.sys == "tf"])):
        for g in ("pick", "not pick", "no sector"):
            z = Z[Z.grp == g]
            if len(z):
                print(f"R| {sysn:9} {g:9} n {len(z):3} (open {int(z.open.sum()):2}) | avg {z.ret.mean() * 100:+6.2f}% | vs Nifty {z.vs.mean() * 100:+6.2f} pts | "
                      f"up {(z.ret > 0).mean() * 100:3.0f}% | beat Nifty {(z.vs > 0).mean() * 100:3.0f}% | median {z.ret.median() * 100:+.2f}% | hold {z.hold.mean():.0f}d", flush=True)
    # equal-weight daily basket of open trades in each group
    R1 = C.pct_change()
    days = C.index[C.index >= START]
    for g in ("pick", "not pick"):
        Z = T[T.grp == g]; nav = 1.0; navs = []
        for t in days:
            o = Z[(Z.d < t) & (Z.dx >= t)]
            rr = [R1.at[t, s] for s in o.sym if s in R1.columns and pd.notna(R1.at[t, s])]
            nav *= 1 + (np.mean(rr) if rr else 0.0); navs.append(nav)
        print(f"R| basket {g:9}: {(nav - 1) * 100:+.1f}% from {days[0].date()} (avg {np.mean([len(Z[(Z.d < t) & (Z.dx >= t)]) for t in days]):.0f} open)", flush=True)
    print(f"R| Nifty 50 same days: {(nf.iloc[-1] / nf.asof(days[0] - pd.Timedelta(days=1)) - 1) * 100:+.1f}%", flush=True)
    for r in T[T.grp == "pick"].sort_values("d").itertuples():
        print(f"R|   pick {r.d.date()} {r.sym:12} {'Mom' if r.sys == 'mom' else 'Cup'} {r.why:28} {r.ret * 100:+6.1f}% vs {r.vs * 100:+6.1f}{' open' if r.open else ''}", flush=True)


if __name__ == "__main__":
    main()
