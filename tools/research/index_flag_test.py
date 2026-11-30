"""Index shortlist flags, 2016-26: what did an NSE index do after it was FIRST flagged? (30 Nov 2026, Amritpal: "same way if midcap,
smallcap, or any broader sector flagged, whats the gain..." -> "yes" to testing sector/theme indices only, 1 and 3 months after the flag).
Data: data/scan/sector_hist.csv.gz (NSE daily index closes since Nov 2015, the file the app's Indices tab uses).
Each Friday the app's rules are replayed with data to that day (tools/sector_state.state + shortlist): uptrend (above a rising 30-week
SMA), 6-month RS vs Nifty 50 > 0, then groups cup_breakout > new_high > cup_forming > near > trend, leading first, RS rising, RS.
A FLAG = the index enters the list (or the top 5) after at least 4 weeks off it. Return from the flag-day close to 21 / 63 sessions
later, vs Nifty 50 and Nifty 500 over the same days. Index kinds: BROAD/COMPOSITE (Nifty 50/500/mid/small, ESG, Liquid 15, IPO,
Shariah, corporate groups, multicap, MNC, conglomerate, services, SME, REITs) vs SECTOR/THEME (the rest). Prints a summary."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import sector_state as SS  # noqa: E402

BROAD_KEYS = ("NIFTY 50", "NIFTY 500", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250", "ESG", "LIQUID 15", "NIFTY IPO", "SHARIAH", "AHIMSA",
              "CORPORATE GROUP", "MAATR", "MULTICAP", "NIFTY MNC", "CONGLOMERATE", "SERVICES SECTOR", "SME EMERGE", "REITS")
SL_ORD = {"cup_breakout": 0, "new_high": 1, "cup_forming": 2, "near": 3, "trend": 4}


def kind(name):
    return "broad" if name in ("NIFTY 50", "NIFTY 500") or any(k in name for k in BROAD_KEYS[2:]) else "sector"


def main():
    H = pd.read_csv("data/scan/sector_hist.csv.gz", parse_dates=["Date"])
    P = H.pivot(index="Date", columns="INDEX", values="CLOSE").sort_index()
    D = P.index; fridays = [d for d in pd.Series(D).groupby(pd.Series(D).dt.to_period("W-FRI")).max()][35:]
    n50 = P["NIFTY 50"]; n500 = P["NIFTY 500"]
    rows = []
    for d in fridays:
        Q = P.loc[:d]; m = Q["NIFTY 500"].dropna()
        mret = float(m.iloc[-1] / m.iloc[-64] - 1) if len(m) > 64 else np.nan
        L = []
        for name in Q.columns:
            if name in ("NIFTY 50", "NIFTY 500"):
                continue
            c = Q[name].dropna()
            if len(c) < 160 or c.index[-1] != d:
                continue
            st = SS.state(c, mret, Q["NIFTY 50"])
            if not st:
                continue
            sl = SS.shortlist(st)
            if sl:
                L.append((name, sl, st))
        L.sort(key=lambda z: (SL_ORD.get(z[1], 9), -(z[2]["tag"] == "leading"), -(1 if z[2].get("rs_6m_up") else 0), -(z[2].get("rs_6m") or -999)))
        top_all = [z[0] for z in L[:5]]
        top_sec = [z[0] for z in L if kind(z[0]) == "sector"][:5]
        for rank, (name, sl, st) in enumerate(L):
            rows.append(dict(d=d, name=name, sl=sl, top5=name in top_all, top5s=name in top_sec, kind=kind(name)))
    W = pd.DataFrame(rows)
    i_of = {d: i for i, d in enumerate(D)}

    def fwd(name, d, h):
        i = i_of[d]
        if i + h >= len(D):
            return None
        a = P[name].iloc[i]; b = P[name].iloc[i + h]
        if not (np.isfinite(a) and np.isfinite(b)):
            return None
        return (b / a - 1) * 100, (n50.iloc[i + h] / n50.iloc[i] - 1) * 100, (n500.iloc[i + h] / n500.iloc[i] - 1) * 100

    def flags(mask):
        """first week an index meets `mask` after >= 4 weeks without it"""
        X = W[mask][["d", "name"]]
        out = []
        weeks = sorted(W.d.unique()); wi = {d: k for k, d in enumerate(weeks)}
        last = {}
        for r in X.sort_values("d").itertuples():
            k = wi[r.d]
            if r.name not in last or k - last[r.name] > 4:
                out.append((r.d, r.name))
            last[r.name] = k
        return out

    tests = [("Top 5, all indices (as the app now)", W.top5),
             ("Top 5, sector/theme only", W.top5s),
             ("Any shortlist, sector/theme", W.kind.eq("sector")),
             ("Any shortlist, broad/composite", W.kind.eq("broad")),
             ("cup_breakout / new_high, sector/theme", W.kind.eq("sector") & W.sl.isin(["cup_breakout", "new_high"])),
             ("cup_breakout only, sector/theme", W.kind.eq("sector") & W.sl.eq("cup_breakout"))]
    print(f"weeks {W.d.nunique()} ({W.d.min():%Y-%m-%d} -> {W.d.max():%Y-%m-%d}), indices {P.shape[1]}")
    for nm, mask in tests:
        F = flags(mask)
        for h, lab in ((21, "1 month"), (63, "3 months")):
            R = [x for x in (fwd(n, d, h) for d, n in F) if x]
            if not R:
                continue
            a = np.array(R)
            ex50 = a[:, 0] - a[:, 1]; ex500 = a[:, 0] - a[:, 2]
            recent = [x for (d, n), x in zip(F, (fwd(n, d, h) for d, n in F)) if x and d >= pd.Timestamp("2023-01-01")]
            rc = np.array(recent) if recent else None
            print(f"{nm:42} {lab:8} n {len(a):4} | avg {a[:, 0].mean():+5.2f}% | vs Nifty 50 {ex50.mean():+5.2f} (beat {(ex50 > 0).mean() * 100:3.0f}%) "
                  f"| vs Nifty 500 {ex500.mean():+5.2f} (beat {(ex500 > 0).mean() * 100:3.0f}%)"
                  + (f" | 2023+ n {len(rc)} vs N50 {(rc[:, 0] - rc[:, 1]).mean():+5.2f} beat {((rc[:, 0] - rc[:, 1]) > 0).mean() * 100:3.0f}%" if rc is not None else ""))
    # by index (top 5 sector/theme, 3 months)
    F = flags(W.top5s); by = {}
    for d, n in F:
        x = fwd(n, d, 63)
        if x:
            by.setdefault(n, []).append(x[0] - x[1])
    print("by index (top 5 sector/theme, 3 months, vs Nifty 50, n>=4):")
    for n, v in sorted(by.items(), key=lambda kv: -np.mean(kv[1])):
        if len(v) >= 4:
            print(f"  {n:45} n {len(v):2} avg {np.mean(v):+5.2f} beat {np.mean(np.array(v) > 0) * 100:3.0f}%")


if __name__ == "__main__":
    main()
