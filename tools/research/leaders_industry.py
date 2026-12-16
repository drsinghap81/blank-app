"""Follow-the-leaders at group level (17 Dec 2026, Amritpal: "is similar thing applicable to sectors, industries too").
Same corrections and turn as leaders_hold.py (Nifty >= 8% / 5% below its 1-year high; turn = Nifty above its 21 EMA and 3% off the low;
60-session entry window). Groups:
  industries : equal-weight index of liquid members per Yahoo industry (data/universe/nse_industry.csv), >= 4 members
  sectors    : NSE sector indices (data/scan/index_ohlcv.csv.gz), broad-market indices left out
At every new index low each group is classed (as stocks were): STRONG (above its own correction low, fell <= half the Nifty),
HOLD (above its low, fell less than the Nifty), LAG (fell >= 2x the Nifty), MID (the rest).
Tests:
  A. group itself: buy every group at the turn close (next close), hold 20 / 40 / 60 sessions, return vs Nifty; by class.
  B. stocks: every stock's first 20-day-high breakout in the window (as leaders_hold, chandelier exit, 0.5% cost), split by its
     industry's class, and by stock class x industry class.
Per correction, newest first."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import flag_volume as FV  # noqa: E402
import leaders_hold as LH  # noqa: E402
import ms_scans as MS  # noqa: E402

COST = 0.005
BROAD = ("NIFTY 50", "NIFTY NEXT 50", "NIFTY 100", "NIFTY 200", "NIFTY 500", "NIFTY MIDCAP", "NIFTY SMALLCAP", "NIFTY MICROCAP", "NIFTY TOTAL",
         "NIFTY LARGEMIDCAP", "NIFTY MIDSMALL", "INDIA VIX", "NIFTY50", "SENSEX", "NIFTY MID")


def classify(ci, p0, t, ni_dd):
    """class of one series at index t of a correction that started at p0 (ci = close array)."""
    s_dd = 1 - ci[t] / np.nanmax(ci[p0:t + 1]); low = np.nanmin(ci[p0:t - 4])
    if ci[t] > low and s_dd < ni_dd:
        return "STRONG" if s_dd <= ni_dd / 2 else "HOLD"
    return "LAG" if s_dd >= 2 * ni_dd else "MID"


def main():
    P = FV.load()
    nif = yf.download("^NSEI", start="2015-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    nif.index = pd.to_datetime(nif.index).tz_localize(None)
    ind = pd.read_csv("data/universe/nse_industry.csv").set_index("symbol")["industry"].dropna().to_dict()
    # industry equal-weight indices (liquid members, daily returns clipped)
    R = {}; L = {}
    for s, x in P.items():
        R[s] = x.CLOSE.pct_change().clip(-0.2, 0.2); L[s] = (x.CLOSE * x.VOL).rolling(20).mean() >= 5e7
    R = pd.DataFrame(R).reindex(nif.index); L = pd.DataFrame(L).reindex(nif.index).fillna(False)
    G = {}
    for g in sorted({ind[s] for s in R.columns if s in ind}):
        mem = [s for s in R.columns if ind.get(s) == g]
        if len(mem) < 4:
            continue
        r = R[mem].where(L[mem].shift(1).fillna(False)).mean(axis=1)
        cnt = L[mem].sum(axis=1)
        if (cnt >= 4).mean() < 0.5:
            continue
        G["IND " + g] = (1 + r.fillna(0)).cumprod()
    X = pd.read_csv("data/scan/index_ohlcv.csv.gz", parse_dates=["Date"])
    for k, d in X.groupby("INDEX"):
        if any(k.upper().startswith(b) for b in BROAD) or "EQUAL" in k.upper() or "ALPHA" in k.upper() or "QUALITY" in k.upper() or "VALUE" in k.upper() \
                or "LOW VOL" in k.upper() or "MOMENTUM" in k.upper() or "DIVIDEND" in k.upper() or "GROWTH" in k.upper():
            continue
        s = d.set_index("Date").Close.sort_index(); s = s[~s.index.duplicated()]
        if s.index[0] <= pd.Timestamp("2018-01-01"):
            G["SEC " + k] = s.reindex(nif.index).ffill()
    print(f"R| stocks {len(P)}, industry indices {sum(k.startswith('IND') for k in G)}, sector indices {sum(k.startswith('SEC') for k in G)}", flush=True)
    NI = nif.to_numpy(); D = nif.index
    for th in (0.08, 0.05):
        ep, newlow, window, depth, _ = LH.episodes(nif, th)
        ep_start = {}; cls = {}                     # (episode, group) -> class at the latest new low
        turn = {}                                   # episode -> first window index
        CL = {}                                     # (date idx) -> {group: class} snapshot at that day
        for t in range(260, len(D)):
            e_ = ep[t]
            if e_ is None:
                continue
            p0 = ep_start.setdefault(e_, D.searchsorted(e_))
            if newlow[t] and t - p0 >= 10:
                ni_dd = 1 - NI[t] / NI[p0:t + 1].max()
                for g, ser in G.items():
                    ci = ser.to_numpy()
                    if np.isfinite(ci[p0]) and np.isfinite(ci[t]):
                        cls[(e_, g)] = classify(ci, p0, t, ni_dd)
            if window[t] and e_ not in turn:
                turn[e_] = t
            CL[t] = {g: cls.get((e_, g)) for g in G} if window[t] else None
        # ---- A. groups bought at the turn
        print(f"R| ===== {th * 100:.0f}% corrections: groups bought at the turn (next close), vs Nifty", flush=True)
        rows = []
        for e_, t in turn.items():
            j = t + 1
            for g, ser in G.items():
                c_ = cls.get((e_, g))
                if c_ is None:
                    continue
                ci = ser.to_numpy()
                for h in (20, 40, 60):
                    k = min(j + h, len(D) - 1)
                    if k <= j or not np.isfinite(ci[j]) or not np.isfinite(ci[k]):
                        continue
                    rows.append(dict(ep=e_, g=g, kind=g[:3], cls=c_, h=h, ret=ci[k] / ci[j] - 1, vs=ci[k] / ci[j] - NI[k] / NI[j]))
        A = pd.DataFrame(rows)
        for kind in ("IND", "SEC"):
            for h in (20, 40, 60):
                Z = A[(A.kind == kind) & (A.h == h)]
                s_ = " | ".join(f"{c}: n {len(Z[Z.cls == c]):3d} vs Nifty {Z[Z.cls == c].vs.mean() * 100:+5.2f}% (beat {(Z[Z.cls == c].vs > 0).mean() * 100:3.0f}%)"
                                for c in ("STRONG", "HOLD", "MID", "LAG") if (Z.cls == c).any())
                print(f"R|   {kind} {h}d  {s_}", flush=True)
        print("R|   per correction, industries 40d (newest first): STRONG / HOLD / MID / LAG avg vs Nifty", flush=True)
        for e_ in sorted(A.ep.unique(), reverse=True):
            Z = A[(A.ep == e_) & (A.kind == "IND") & (A.h == 40)]
            print(f"R|     {pd.Timestamp(e_).date()}  " + "  ".join(f"{c} {Z[Z.cls == c].vs.mean() * 100:+5.1f}% (n{len(Z[Z.cls == c])})" for c in ("STRONG", "HOLD", "MID", "LAG")), flush=True)
            top = Z[Z.cls == "STRONG"].sort_values("vs", ascending=False).head(4)
            if len(top):
                print("R|        strong then: " + ", ".join(f"{r.g[4:][:28]} {r.vs * 100:+.0f}%" for r in top.itertuples()), flush=True)
        # ---- B. stock breakouts by their industry's class
        T = []
        for s, x in P.items():
            gname = "IND " + ind.get(s, "")
            if gname not in G:
                continue
            o, h_, l, c, v = (x[k].to_numpy(float) for k in ("OPEN", "HIGH", "LOW", "CLOSE", "VOL")); Dx = x.index; n = len(c)
            if n < 300:
                continue
            pos = D.get_indexer(Dx)
            val = MS.sma(c * v, 20) / 1e7; A_ = MS.atr(h_, l, c); e10, e21 = MS.ema(c, 10), MS.ema(c, 21)
            hi20 = MS.rolling_max(h_, 20); done = set(); scls = {}
            for t in range(260, n - 1):
                ti = pos[t]
                if ti < 0 or ep[ti] is None:
                    continue
                e_ = ep[ti]; p0 = ep_start.get(e_)
                if p0 is None:
                    continue
                p0s = Dx.searchsorted(D[p0])
                if newlow[ti] and t - p0s >= 10:
                    ni_dd = 1 - NI[ti] / NI[p0:ti + 1].max(); scls[e_] = classify(c, p0s, t, ni_dd)
                if not window[ti] or e_ in done or val[t] < 10 or c[t] < 100:
                    continue
                if c[t] > hi20[t - 1] and c[t - 1] <= hi20[t - 2]:
                    done.add(e_); j = t + 1
                    k, px = MS.exit_walk(o, h_, l, c, A_, e10, e21, j, "chand", None)
                    kk = pos[k] if pos[k] >= 0 else ti
                    r = px / c[j] - 1 - COST
                    T.append(dict(ep=e_, icls=(CL.get(ti) or {}).get(gname) or "?", scls=scls.get(e_, "?"), ret=r, vs=r - (NI[kk] / NI[pos[j]] - 1 if pos[j] >= 0 else 0)))
        T = pd.DataFrame(T, columns=["ep", "icls", "scls", "ret", "vs"])
        def line(lab, Z):
            if len(Z) < 10:
                print(f"R|     {lab:34s} n {len(Z)}", flush=True); return
            pf = Z.ret[Z.ret > 0].sum() / max(1e-9, -Z.ret[Z.ret < 0].sum())
            print(f"R|     {lab:34s} n {len(Z):4d} | win {(Z.ret > 0).mean() * 100:3.0f}% | avg {Z.ret.mean() * 100:+6.2f}% | vs Nifty {Z.vs.mean() * 100:+6.2f}% | PF {pf:4.2f}", flush=True)
        print(f"R| --- {th * 100:.0f}%: stock breakouts by their INDUSTRY's class (chandelier exit)", flush=True)
        for c_ in ("STRONG", "HOLD", "MID", "LAG"):
            line(f"industry {c_}", T[T.icls == c_])
        line("all", T)
        print("R|   stock class x industry class", flush=True)
        for sc in ("STRONG", "HOLD", "MID", "LAG"):
            for ic in ("STRONG+HOLD", "MID+LAG"):
                Z = T[(T.scls == sc) & (T.icls.isin(ic.split("+")))]
                line(f"stock {sc} / industry {ic}", Z)
        print("R|   per correction (newest first): industry STRONG+HOLD vs MID+LAG", flush=True)
        for e_ in sorted(T.ep.unique(), reverse=True):
            Z = T[T.ep == e_]
            line(f"{pd.Timestamp(e_).date()} ind strong/hold", Z[Z.icls.isin(["STRONG", "HOLD"])])
            line(f"{pd.Timestamp(e_).date()} ind mid/lag", Z[Z.icls.isin(["MID", "LAG"])])


if __name__ == "__main__":
    main()
