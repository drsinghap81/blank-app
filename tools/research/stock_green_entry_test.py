"""Buy when the stock's line-chart background turns green (1 Dec 2026, Amritpal: "Are you buying when a stocks background turn green and
the previous trend of line is rising" -> "Yes pilot test first").

Same weekly formulas as the app (tools/rotation_stocks.py): stock vs its sector index, RS-ratio = 100 x RS / 10-week avg, momentum =
3-week avg of 100 x ratio / last week's. Signal at a Friday close: the stock turns Leading (green) vs its sector this week (not Leading
the week before) AND its relative line (stock / sector) is higher than 4 weeks earlier. Fill = next session's open + 0.15%, 0.4% costs.
Exits (checked at Friday closes, sell next open):  red = the first week the stock is Lagging;  amber = the first week it is not Leading.
Variants: A green + rising; B = A and the sector Leading/Improving vs Nifty 50 that week; C = green but the line NOT rising (control).
Universe: today's approximate Nifty 500 sector sets (tools/sector_weights.py nse_members; survivorship bias); a stock in several sectors
is tested against each, one open trade per stock. Entries from START (default 1 Jun 2026); open trades marked at the last close.
1 Dec 2026 (Amritpal: "Ok test reentry"): re-entry versions - R1 the stock goes Weakening -> Leading vs its sector (amber straight back to
green); R2 = R1 and the line rising; R3 = any green turn while the SECTOR re-entered (Weakening -> Leading vs Nifty 50) in the last 2
weeks; R4 = on the week the SECTOR re-enters, buy every member stock that is Leading or Improving vs the sector.
Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
from sector_rrg import NAMES  # noqa: E402
from sector_weights import nse_members  # noqa: E402

START = pd.Timestamp(os.environ.get("START") or "2026-06-01")
COST, BUF = 0.004, 0.0015


def quads(W, B):
    rs = 100 * W.div(B, axis=0); ratio = 100 * rs / rs.rolling(10).mean(); mom = (100 * ratio / ratio.shift(1)).rolling(3).mean()
    q = np.where((ratio >= 100) & (mom >= 100), "L", np.where(ratio >= 100, "W", np.where(mom < 100, "G", "I")))
    return pd.DataFrame(q, index=W.index, columns=W.columns).where(ratio.notna() & mom.notna())


def main():
    I = pd.read_csv("data/scan/index_ohlcv.csv.gz", parse_dates=["Date"]).pivot_table(index="Date", columns="INDEX", values="Close").sort_index()
    IW = I.resample("W-FRI").last(); NW = IW["NIFTY 50"]; nifty = I["NIFTY 50"].ffill()
    secs = [k for k in NAMES if k in IW.columns]; SQ = quads(IW[secs], NW)
    M, _mc, _u = nse_members(); inv = {v: k for k, v in NAMES.items()}
    want = set().union(*M.values())
    P = {s: x for s, x in AC.load().items() if s in want}
    print(f"R| stocks loaded {len(P)} of {len(want)}", flush=True)
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); O = pd.DataFrame({s: x.O for s, x in P.items()}).reindex(C.index)
    CW = C.resample("W-FRI").last(); last = C.index[-1]
    nxt = lambda d: C.index[C.index.searchsorted(d, side="right")] if C.index.searchsorted(d, side="right") < len(C.index) else None  # noqa: E731
    rows = []
    for nm, mem in M.items():
        ix = inv.get(nm)
        cols = [s for s in mem if s in CW.columns]
        if ix not in IW.columns or not cols:
            continue
        b = IW[ix].reindex(CW.index).ffill(); Q = quads(CW[cols], b); rel = CW[cols].div(b, axis=0)
        bd = I[ix].reindex(C.index).ffill()
        for s in cols:
            q = Q[s]; r = rel[s]; wk = q.index
            sqs = SQ[ix].reindex(wk) if ix in SQ.columns else pd.Series(index=wk, dtype=object)
            sre = [(i >= 1 and sqs.iloc[i] == "L" and sqs.iloc[i - 1] == "W") for i in range(len(wk))]   # sector re-entry this week
            for i in range(5, len(wk)):
                if wk[i] < START - pd.Timedelta(days=7) or pd.isna(q.iloc[i - 1]):
                    continue
                turn = q.iloc[i] == "L" and q.iloc[i - 1] != "L"
                r4 = sre[i] and q.iloc[i] in ("L", "I")
                if not (turn or r4):
                    continue
                d0 = nxt(wk[i])
                if d0 is None or d0 < START or pd.isna(O.at[d0, s]):
                    continue
                rising = bool(r.iloc[i] > r.iloc[i - 4])
                sq = SQ[ix].asof(wk[i]) if ix in SQ.columns else None
                px = O.at[d0, s] * (1 + BUF)
                for ex in ("red", "amber"):
                    j = next((k for k in range(i + 1, len(wk)) if (q.iloc[k] == "G" if ex == "red" else q.iloc[k] != "L")), None)
                    d1 = nxt(wk[j]) if j is not None else None
                    if d1 is None:
                        xp, d1, op = C[s].ffill().iloc[-1], last, True
                    else:
                        xp, op = O.at[d1, s], False
                    if pd.isna(xp):
                        continue
                    ret = xp / px - 1 - COST
                    nr = nifty.asof(d1) / nifty.asof(d0 - pd.Timedelta(days=1)) - 1
                    sr = bd.asof(d1) / bd.asof(d0 - pd.Timedelta(days=1)) - 1
                    rows.append(dict(s=s, sec=nm, d0=d0, d1=d1, ex=ex, rising=rising, sec_ok=sq in ("L", "I"), turn=turn, re=turn and q.iloc[i - 1] == "W",
                                     sre2=turn and any(sre[max(0, i - 1):i + 1]), r4=r4, ret=ret, vn=ret - nr, vs=ret - sr, open=op,
                                     wks=(d1 - d0).days / 7))
    T = pd.DataFrame(rows)
    if T.empty:
        print("R| no signals"); return
    T = T.sort_values(["d0", "turn"], ascending=[True, False]).drop_duplicates(["s", "d0", "ex"])            # one signal per stock per day
    print(f"R| entries from {START.date()} to {last.date()}; Nifty 50 same span {(nifty.iloc[-1] / nifty.asof(START - pd.Timedelta(days=1)) - 1) * 100:+.1f}%", flush=True)

    def line(lab, Z, ex):
        if len(Z):
            print(f"R| exit {ex:5} {lab:24} n {len(Z):4} (open {int(Z.open.sum()):3}) | avg {Z.ret.mean() * 100:+6.2f}% | vs Nifty {Z.vn.mean() * 100:+6.2f} | "
                  f"vs sector {Z.vs.mean() * 100:+6.2f} | up {(Z.ret > 0).mean() * 100:3.0f}% | beat Nifty {(Z.vn > 0).mean() * 100:3.0f}% | median {Z.ret.median() * 100:+.2f}% | "
                  f"hold {Z.wks.mean():.1f} wk", flush=True)
    full = START < pd.Timestamp("2020-01-01")
    pers = [(last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2023-01-01"), "2023+"), (START, "all")] if full else [(START, "pilot")]
    for a_, plab in pers:
        print(f"R| ---- {plab} (entries from {a_.date()}); Nifty 50 {(nifty.iloc[-1] / nifty.asof(a_) - 1) * 100:+.1f}%", flush=True)
        for ex in ("red", "amber"):
            X = T[(T.ex == ex) & (T.d0 >= a_)]
            Tn = X[X.turn]
            V = [("all green turns", Tn), ("R1 stock re-entry", Tn[Tn.re]), ("R3 green, sector re-ent", Tn[Tn.sre2]), ("R4 sector re-ent basket", X[X.r4])]
            if not full:
                V = [("A green + rising", Tn[Tn.rising]), ("B A + sector L/I", Tn[Tn.rising & Tn.sec_ok]), ("C green, NOT rising", Tn[~Tn.rising]),
                     ("R2 R1 + rising", Tn[Tn.re & Tn.rising]), ("R1 + sector L/I", Tn[Tn.re & Tn.sec_ok]), ("green from blue/red", Tn[~Tn.re])] + V
            for lab, Z in V:
                line(lab, Z, ex)
    if full:
        for ex in ("red", "amber"):
            X = T[T.ex == ex]
            for lab, Z in (("all green", X[X.turn]), ("R1", X[X.turn & X.re]), ("R3", X[X.sre2]), ("R4", X[X.r4])):
                Z = Z.assign(y=Z.d0.dt.year)
                print(f"R|   {ex:5} {lab:9} by year (avg vs Nifty, n): " + " | ".join(f"{y} {g.vn.mean() * 100:+.1f} ({len(g)})" for y, g in Z.groupby("y")), flush=True)
                P_ = Z.rename(columns={"d0": "d", "d1": "dx", "s": "sym"})
                for a_, plab in pers:
                    q = P_[P_.d >= a_]
                    if len(q) > 5:
                        cg, dd = AC.port(q)
                        print(f"R|   {ex:5} {lab:9} 10-slot portfolio {plab:7}: {cg:+.1f}% a year, worst fall {dd:.1f}%", flush=True)
        for a_, plab in pers:
            print(f"R|   Nifty 50 {plab:7}: {((nifty.iloc[-1] / nifty.asof(a_)) ** (365.25 / max(1, (nifty.index[-1] - a_).days)) - 1) * 100:+.1f}% a year", flush=True)

if __name__ == "__main__":
    main()
