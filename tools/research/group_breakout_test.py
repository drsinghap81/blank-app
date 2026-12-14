"""15 Dec 2026 (Amritpal: "add buy button in all green baskets in top down ... I should be able to buy any industry or theme that's
making ath cup breakout or a trendline breakout" -> buy = the group's 5 strongest stocks, "Trade and SL as per system", test first).

Groups and states exactly as the Top-down screen (tools/align.py): equal-weight weekly line of each NSE industry / Nifty theme / sector
from its liquid members (>= Rs 5 cr/day, point in time, 3+ stocks), state() on weekly closes. SIGNAL = the week the group turns
Cup up or Trendline up (wk == 0). One trade per group at a time. Today's group members (survivorship flatters every figure).
BUY at the next session's open: the group's 5 strongest liquid members (6-month return on the signal day), equal money, 0.4% round trip.
EXITS (the Weekly trendline / weekly cup system rules):
  G   group line: stop = lowest weekly close of the last 4 weeks (skipped if > 20% away); exit all 5 at the next open after a weekly
      close of the group under the stop or under its 10-week average; max 120 weeks
  G2R group line: stop as G, target entry + 2R on a weekly close
  S   each stock its own: stop = its 4-week low (max 20%), filled at min(open, stop); exit next open after a weekly close under its
      10-week average; max 120 weeks
RANDOM: the same exits from random weeks of the same groups (5 draws per signal). Book: 5 slots of 20% (port()).
Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import ath_confirm_test as AC  # noqa: E402
from align import state, DEP_GRP, DEP_IX  # noqa: E402
from rule_baskets_test import port  # noqa: E402

COST = 0.004; START = pd.Timestamp("2010-01-01"); RNG = np.random.default_rng(7)


def main():
    P = AC.load()
    O = pd.DataFrame({s: x.O for s, x in P.items()}).sort_index(); C = pd.DataFrame({s: x.C for s, x in P.items()}).reindex(O.index)
    H = pd.DataFrame({s: x.H for s, x in P.items()}).reindex(O.index); L = pd.DataFrame({s: x.L for s, x in P.items()}).reindex(O.index)
    V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(O.index)
    keep = O.index >= "2006-01-01"; O, C, H, L, V = O[keep], C[keep], H[keep], L[keep], V[keep]
    LQ = ((C * V).rolling(60, min_periods=40).median() >= 5e7).fillna(False)
    R1 = (C / C.shift(1) - 1).clip(-0.2, 0.2); LK = C / C.shift(126) - 1
    days = C.index
    U = pd.read_csv(os.path.join(HERE, "..", "..", "data/universe/nse_industry.csv"))
    TH = pd.read_csv(os.path.join(HERE, "..", "..", "data/universe/themes.csv"))
    G = {}
    for kind, col, df, sc in (("industry", "basic_industry", U, "symbol"), ("theme", "Theme", TH, "Symbol"), ("sector", "sector", U, "symbol")):
        for g, d in df.dropna(subset=[col]).groupby(col):
            m = [s for s in d[sc] if s in C.columns]
            if len(m) >= 3:
                G[(kind, g)] = m
    print(f"R| groups with 3+ loaded members: " + ", ".join(f"{k} {sum(1 for x in G if x[0] == k)}" for k in ("industry", "theme", "sector")), flush=True)
    wk = pd.Series(days, index=days).resample("W-FRI").last().dropna()          # last session of each week
    wpos = days.get_indexer(wk.values)
    # per stock weekly close, 10-week average, 4-week low (point in time at each week end)
    WC = C.iloc[wpos]; WL = L.rolling(5, min_periods=1).min().iloc[wpos]; W10 = WC.rolling(10, min_periods=10).mean()
    L4 = WL.rolling(4, min_periods=4).min()

    def nxt(i):          # the session after day index i
        return i + 1 if i + 1 < len(days) else None

    def basket_g(gl, gpos, w, mode, pick):
        """group-line exits. gl = weekly line (Series by week end), w = signal position in gl, gpos = gl position -> wk position."""
        e_i = nxt(wpos[gpos[w]])
        if e_i is None:
            return None
        c = gl.values; stp = c[max(0, w - 3):w + 1].min(); e_line = c[w]
        if not (stp < e_line) or (e_line - stp) / e_line > 0.20:
            return None
        R = e_line - stp; sma = pd.Series(c).rolling(10).mean().values; x_w = None
        for k in range(w + 1, min(len(c), w + 121)):
            if c[k] <= stp or (mode == "G" and c[k] < sma[k]) or (mode == "G2R" and c[k] >= e_line + 2 * R):
                x_w = k; break
        x_i = nxt(wpos[gpos[x_w]]) if x_w is not None else None
        x_i = x_i if x_i is not None else len(days) - 1
        rs = []
        for s in pick:
            e = O.iat[e_i, O.columns.get_loc(s)]; x = O.iat[x_i, O.columns.get_loc(s)]
            if not (np.isfinite(e) and e > 0):
                continue
            if not np.isfinite(x):
                x = C[s].iloc[:x_i + 1].dropna().iloc[-1]
            rs.append(x / e - 1)
        if not rs:
            return None
        return dict(d=days[e_i], dx=days[x_i], ret=float(np.mean(rs)) - COST, open=x_w is None, wx=x_w)

    def basket_s(w, pick):
        e_i = nxt(wpos[w])
        if e_i is None:
            return None
        rs = []; xs = []
        for s in pick:
            j = C.columns.get_loc(s); e = O.iat[e_i, j]
            if not (np.isfinite(e) and e > 0):
                continue
            stp = L4.iat[w, j]; stp = max(stp, e * 0.80) if np.isfinite(stp) else e * 0.80
            if stp >= e:
                stp = e * 0.97
            x = None; x_i = None
            for k in range(w + 1, min(len(wk), w + 121)):
                seg = range(wpos[k - 1] + 1, wpos[k] + 1)
                hit = [q for q in seg if np.isfinite(L.iat[q, j]) and L.iat[q, j] <= stp and q >= e_i]
                if hit:
                    q = hit[0]; x = min(O.iat[q, j], stp) if np.isfinite(O.iat[q, j]) else stp; x_i = q; break
                if np.isfinite(W10.iat[k, j]) and WC.iat[k, j] < W10.iat[k, j]:
                    q = nxt(wpos[k]); q = q if q is not None else wpos[k]; x = O.iat[q, j] if np.isfinite(O.iat[q, j]) else WC.iat[k, j]; x_i = q; break
            if x is None:
                x_i = min(len(days) - 1, wpos[min(len(wk) - 1, w + 120)]); x = C[s].iloc[:x_i + 1].dropna().iloc[-1]
            rs.append(x / e - 1); xs.append(x_i)
        if not rs:
            return None
        return dict(d=days[e_i], dx=days[max(xs)], ret=float(np.mean(rs)) - COST, open=False, wx=None)

    T = {m: [] for m in ("G", "G2R", "S")}; RN = {m: [] for m in ("G", "G2R", "S")}; now = []
    w0 = int(np.searchsorted(wk.index, START))
    for gi, ((kind, g), mem) in enumerate(G.items()):
        # the group's weekly line, as align._ew but from daily: liquid members' daily returns, 3+ stocks
        lq = LQ[mem]; r = R1[mem].where(lq); cnt = r.notna().sum(axis=1); dr = r.mean(axis=1).where(cnt >= 3)
        if dr.notna().sum() < 300:
            continue
        lv = (1 + dr.fillna(0)).cumprod() * 100; first = dr.first_valid_index(); lv = lv[lv.index >= first]
        gl = lv.reindex(wk.values); gl.index = wk.index; gl = gl.dropna()
        if len(gl) < 80:
            continue
        gpos = wk.index.get_indexer(gl.index); c = gl.values; dep = DEP_IX if kind == "sector" else DEP_GRP
        busy = {m: -1 for m in T}; sig = []
        for q in range(max(60, int(np.searchsorted(gl.index, START))), len(c)):
            lo = max(0, q - 219); s = state(c[lo:q + 1], c[lo:q + 1], c[lo:q + 1], dep)
            if s["st"] in ("cup", "tl") and s.get("wk") == 0:
                sig.append((q, s["st"]))
        for q, st in sig:
            w = gpos[q]; d = days[wpos[w]]
            lk = LK.loc[d, mem][LQ.loc[d, mem]].dropna(); pick = list(lk.sort_values(ascending=False).head(5).index)
            if len(pick) < 3:
                continue
            if q >= len(c) - 9:
                now.append(f"{kind} {g} {st} {d.date()} -> {' '.join(pick)}")
            for m in T:
                if q <= busy[m]:
                    continue
                t = basket_s(w, pick) if m == "S" else basket_g(gl, gpos, q, m, pick)
                if t is None:
                    continue
                t.update(kind=kind, g=g, st=st, sym=g); T[m].append(t)
                busy[m] = (t["wx"] if t.get("wx") is not None else len(c)) if m != "S" else q + 4
                for _ in range(5):                      # random weeks of the same group, same exits
                    rq = int(RNG.integers(max(60, int(np.searchsorted(gl.index, START))), len(c) - 2)); rw = gpos[rq]; rd = days[wpos[rw]]
                    rl = LK.loc[rd, mem][LQ.loc[rd, mem]].dropna(); rp = list(rl.sort_values(ascending=False).head(5).index)
                    if len(rp) < 3:
                        continue
                    rt = basket_s(rw, rp) if m == "S" else basket_g(gl, gpos, rq, m, rp)
                    if rt:
                        rt.update(kind=kind, g=g, st="rand", sym=g + str(_)); RN[m].append(rt)
        if gi % 20 == 0:
            print(f"R| progress {gi}/{len(G)} signals G {len(T['G'])}", flush=True)
    end = days[-1]

    def line(X, lab):
        if len(X) < 5:
            print(f"R| {lab}: n {len(X)}"); return
        X = X.copy(); X["d"] = pd.to_datetime(X.d); X["dx"] = pd.to_datetime(X.dx)
        yrs = (end - START).days / 365.25
        out = [f"n {len(X)} ({len(X) / yrs:.1f}/yr)", f"win {100 * (X.ret > 0).mean():.0f}%", f"avg {100 * X.ret.mean():+.1f}%", f"median {100 * X.ret.median():+.1f}%",
               f"hold {(X.dx - X.d).dt.days.mean() / 7:.0f} wk"]
        for a, b, nm in ((START, pd.Timestamp("2018-12-31"), "2010-18"), (pd.Timestamp("2019-01-01"), end, "2019-now"),
                         (end - pd.Timedelta(days=730), end, "last 2y"), (end - pd.Timedelta(days=365), end, "last 12m")):
            Z = X[(X.d >= a) & (X.d <= b)]
            if len(Z) >= 3:
                out.append(f"{nm} avg {100 * Z.ret.mean():+.1f}% (n {len(Z)})")
        for sl in (5, 10):
            cg, dd = port(X[["d", "dx", "ret", "sym"]], sl); out.append(f"book {sl} slots {cg:+.1f}%/yr worst {dd:.0f}%")
        print(f"R| {lab}: " + " | ".join(out), flush=True)
    for m in T:
        X = pd.DataFrame(T[m]); Rn = pd.DataFrame(RN[m])
        if X.empty:
            continue
        line(X, f"{m} all"); line(Rn, f"{m} RANDOM weeks")
        for k in ("industry", "theme", "sector"):
            line(X[X.kind == k], f"{m} {k}")
        for st in ("cup", "tl"):
            line(X[X.st == st], f"{m} {'Cup up' if st == 'cup' else 'Trendline up'}")
        line(X[X.kind.isin(["industry", "theme"])], f"{m} industry+theme")
        yb = X.assign(y=pd.to_datetime(X.d).dt.year).groupby("y").ret.agg(["mean", "count"])
        print(f"R| {m} by year: " + " ".join(f"{y} {100 * r['mean']:+.1f}%({int(r['count'])})" for y, r in yb.iterrows()), flush=True)
    for s in now[-40:]:
        print("R| recent signal:", s)


if __name__ == "__main__":
    main()
