"""6 Dec 2026 (Amritpal: "My decisions of live approvals will be based on seeing the cup breakouts and cup trendlines happening in market
if not then sectors if not then industry themes stocks in this order, the more they align the good it is. Is there a way I can start
seeing app flow like that. Also in auto if you can show them as bits with stocks that would help me approve").

Top-down alignment, NSE, weekly bars, built each evening inside ath_scan.py -> data/scan/align.json:
  market     NIFTY 500 (and NIFTY 50 / MIDCAP 150 / SMALLCAP 250 for reference) from data/scan/index_ohlcv.csv.gz
  sector     equal-weight index of the sector's liquid stocks (Yahoo sector, data/universe/nse_industry.csv)
  industry   equal-weight index of the basic industry's liquid stocks (3+ stocks)
  theme      equal-weight index of a NIFTY thematic index's liquid members (data/universe/themes.csv, 3+ stocks)
State of each series (the same two setups as the stock systems, on weekly closes):
  cup   a weekly close above the cup rim in the last 8 weeks (rim = highest weekly high of 104 weeks, >= 26 weeks old, the cup at least
        10% deep for an index / sector, as the index watch lists use) and the close is still above the rim
  tl    a weekly close above the cup's down-trendline in the last 8 weeks (from the 156-week high, >= 20 weeks old, through the latest
        lower pivot high, 3 weeks each side, every close since under it) and still above the line, still under the rim
  base  inside a cup, under its trendline / rim: forming (distance to the line shown)
  up    above a rising 30-week average, no cup setup
  down  under the 30-week average
Points for a stock: market / sector / industry / theme each score 2 (cup or tl), 1 (up) or 0; the app shows them as chips.
Watch / decision aid only - not tested as a filter."""
import json
import os

import numpy as np
import pandas as pd

from cupclose import cupclose

DEP_IX, DEP_GRP, RECENT = -0.10, -0.12, 8
MKT_IX = ["NIFTY 500", "NIFTY 50", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250"]


def _line_at(Hh, a, b, w):
    return Hh[a] + (Hh[b] - Hh[a]) * (w - a) / (b - a)


def state(H, L, C, dep, look=156, minage=20, k=3, cup=True):
    """weekly arrays (oldest first) -> dict(st, wk, rim, line, close, d_line, d_rim). Default = the 3-year line (the tested Weekly
    trendline system); look=52, minage=6, k=2, cup=False = the shorter 1-year line a chartist draws through this year's swing highs."""
    H, L, C = (np.asarray(v, float) for v in (H, L, C)); n = len(C)
    out = dict(st="down", close=round(float(C[-1]), 2) if n else None)
    if n < 60:
        return out
    sma = pd.Series(C).rolling(30, min_periods=30).mean().to_numpy()
    if np.isfinite(sma[-1]) and C[-1] > sma[-1] and sma[-1] > sma[-6]:
        out["st"] = "up"
    # cup breakout in the last RECENT weeks, still above the rim
    for w in (range(n - 1, max(n - 1 - RECENT, 30), -1) if cup else ()):
        r = cupclose(H[:w + 1], C[:w + 1], 104, 26, dep)
        if r and C[-1] > r[1]:
            out.update(st="cup", wk=n - 1 - w, rim=round(r[1], 2), d_rim=round((C[-1] / r[1] - 1) * 100, 1)); return out
    # down-trendline of the current cup
    piv = np.zeros(n, bool)
    for q in range(k, n - k):
        if H[q] == H[q - k:q + k + 1].max():
            piv[q] = True
    lo = max(0, n - look - 1); a = lo + int(np.argmax(H[lo:n - minage])) if n - minage > lo else -1
    if a < 0 or H[a:].max() > H[a] or L[a:].min() > (1 + dep) * H[a]:
        return out
    rim = float(H[a]); best = None
    for b in range(a + k + 1, n - k):
        if not (piv[b] and H[b] < H[a]):
            continue
        xs = np.arange(a + 1, n)
        Lv = _line_at(H, a, b, xs)
        cl = C[a + 1:n]
        brk = np.flatnonzero(cl > Lv + 1e-9)
        first = brk[0] + a + 1 if len(brk) else None
        if first is not None and first <= b + k:       # a close above the line before the pivot was confirmed: not a valid line
            continue
        best = (b, first)
    out.update(rim=round(rim, 2), d_rim=round((C[-1] / rim - 1) * 100, 1))
    if best is None:
        out["st"] = "base"; return out
    b, first = best; ln = _line_at(H, a, b, n - 1)
    out.update(line=round(float(ln), 2), d_line=round((C[-1] / ln - 1) * 100, 1), la=int(n - 1 - a), lav=round(rim, 2))
    if first is not None and n - 1 - first < RECENT and C[-1] > ln and C[-1] < rim:
        out.update(st="tl", wk=int(n - 1 - first))
    elif C[-1] <= ln:
        out["st"] = "base"
    return out


def _ew(weekly, members, minn=3):
    """equal-weight weekly index from member weekly closes (returns clipped at +-40% a week) -> closes, or None."""
    cols = [(weekly[s]["c"] if isinstance(weekly[s], pd.DataFrame) else weekly[s]).rename(s) for s in members if s in weekly]
    if len(cols) < minn:
        return None, 0
    D = pd.concat(cols, axis=1).sort_index()
    R = D.pct_change(fill_method=None).clip(-0.4, 0.4)
    cnt = R.notna().sum(axis=1); r = R.mean(axis=1).where(cnt >= minn)
    r = r.dropna()
    if len(r) < 60:
        return None, len(cols)
    return (1 + r).cumprod() * 100, len(cols)


def build(weekly, out_path, asof=None, idx_path="data/scan/index_ohlcv.csv.gz"):
    """weekly: {symbol: pd.Series of weekly closes (W-FRI)} of liquid NSE stocks."""
    U = pd.read_csv("data/universe/nse_industry.csv")
    TH = pd.read_csv("data/universe/themes.csv")
    res = dict(asof=asof, rule=__doc__.split("\n\n")[1] if "\n\n" in __doc__ else "", market=[], sectors=[], industries=[], themes=[], stocks={})

    def row(name, H, L, C, dep, n=None, kind=""):
        s = state(H, L, C, dep); s["name"] = name
        if hasattr(C, "index") and len(C):
            s["t1"] = str(pd.Timestamp(C.index[-1]).date())
        if n:
            s["n"] = n
        k = min(len(C), 160); s["spark"] = [round(float(v), 2) for v in np.asarray(C, float)[-k:]]
        return s
    try:
        IX = pd.read_csv(idx_path, parse_dates=["Date"])
        for nm in MKT_IX:
            d = IX[IX.INDEX == nm].set_index("Date").sort_index()
            if len(d) < 300:
                continue
            W = pd.DataFrame({"h": d.High.resample("W-FRI").max(), "l": d.Low.resample("W-FRI").min(), "c": d.Close.resample("W-FRI").last()}).dropna()
            res["market"].append(row(nm, W.h, W.l, W.c, DEP_IX))
    except Exception as e:  # noqa: BLE001
        print("align market", str(e)[:80])
    sec = U.dropna(subset=["sector"]).groupby("sector").symbol.apply(list)
    ind = U.dropna(subset=["basic_industry"]).groupby("basic_industry").symbol.apply(list)
    thm = TH.groupby("Theme").Symbol.apply(list)
    for key, groups, dep in (("sectors", sec, DEP_IX), ("industries", ind, DEP_GRP), ("themes", thm, DEP_GRP)):
        for g, mem in groups.items():
            c, k = _ew(weekly, mem)
            if c is None:
                continue
            res[key].append(row(g, c, c, c, dep, n=k))
    rank = {"cup": 0, "tl": 1, "base": 2, "up": 3, "down": 4}
    for key in ("sectors", "industries", "themes"):
        res[key].sort(key=lambda r: (rank[r["st"]], -(r.get("d_line") or r.get("d_rim") or 0)))
    th_of = TH.groupby("Symbol").Theme.apply(list).to_dict()
    # 6 Dec 2026 (Amritpal, ABREL: "Don't you think abrel is near a trendline" -> "Yes"): each liquid stock's own weekly setup, on the
    # 3-year line (the tested system) and on a 1-year line (this year's swing highs), so a group's leaders show before a system signals
    res["st"] = {}
    for sym, x in weekly.items():
        if not isinstance(x, pd.DataFrame) or len(x) < 60:
            continue
        try:
            a3 = state(x.h, x.l, x.c, -0.20); a1 = state(x.h, x.l, x.c, -0.10, look=52, minage=6, k=2, cup=False)
            d = lambda s_: s_.get("d_line") if s_.get("d_line") is not None else s_.get("d_rim")      # noqa: E731
            res["st"][sym] = [a3["st"], d(a3), a1["st"], d(a1), a3.get("wk"), a1.get("wk")]
        except Exception:  # noqa: BLE001
            pass
    for _, r in U.iterrows():          # every listed stock (signals can come from stocks under the index-member liquidity floor)
        res["stocks"][r.symbol] = [r.sector if isinstance(r.sector, str) else None, r.basic_industry if isinstance(r.basic_industry, str) else None,
                                   th_of.get(r.symbol, [])]
    try:                               # stocks missing from the industry file: their Industry Pulse group, if it is one of ours
        gp = json.load(open("data/scan/group_pulse.json")).get("stock") or {}
        ind_names = {r["name"] for r in res["industries"]}
        for sym, v in gp.items():
            if sym not in res["stocks"]:
                res["stocks"][sym] = [None, v[0] if v and v[0] in ind_names else None, th_of.get(sym, [])]
    except Exception:  # noqa: BLE001
        pass
    json.dump(res, open(out_path, "w"), separators=(",", ":"), allow_nan=False)
    cnt = {k: {s: sum(1 for r in res[k] if r["st"] == s) for s in rank} for k in ("sectors", "industries", "themes")}
    print("align:", [(m["name"], m["st"]) for m in res["market"]], cnt)
    return res


if __name__ == "__main__":     # quick check on the index file alone
    import sys
    os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    print(build({}, sys.argv[1] if len(sys.argv) > 1 else "/tmp/align_test.json")["market"])
