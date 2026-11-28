"""Fit the app's Top Bottom rules to the course's real-money record (29 Nov 2026, Amritpal: "You have full sheet Data now. Keep current algo
but try optimising it to get as close as possible to each row").

Course record: TFT Banknifty New, 119 trades 10 Jun 2019 - 10 Jun 2022 (CSV next to this script's caller, passed as argv[1]).
Engine: the live rules (run_live) generalised with switches, on Bank Nifty near-month futures daily bars (data/futures/BANKNIFTY.csv):
  buffer        points (bpts) or % (bpct) beyond the top / bottom; V rule: move INTO the turn < vleg % -> add vbuf %
  use_once      a level trades once (live) or may be re-entered the next time price crosses it
  sar           "sys" = reverse only when stopped at the system point (live); "any" = reverse on every stop (course "stop and reverse")
  day_sl        entry-day stop % (live 1); max_sl % (live 2); be % breakeven (live 2, None = off); gap % (live 1, None = off)
Entry-day stop on daily bars: hit when the day's range touches it after the entry is assumed (pessimistic) - the course's own -1% rows.
Score per course row: ENTRY match = an engine trade on the same side whose entry date is within 1 trading day and entry price within
0.5%; EXIT match = that trade's exit within 0.5% of the course exit. Reported: entry matches, exit matches, engine trades in the window
(fewer extra trades = closer), points in the window, and points 2012-Jun 2019 and Jul 2022-Nov 2026 (outside the fitted record)."""
import itertools
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
from topbottom_backtest import confirmed_swings  # noqa: E402

FUT = os.path.join(os.path.dirname(os.path.dirname(HERE)), "data", "futures", "BANKNIFTY.csv")


def sim(df, bpts=25.0, bpct=None, vleg=None, vbuf=0.5, use_once=True, sar="sys", day_sl=1.0, max_sl=2.0, be=2.0, gap=1.0):
    o, h, l, c = (df[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))
    idx = df.index; n = len(c)
    T, B, pv = confirmed_swings(c, 0.0)
    leg = {}
    if vleg is not None:
        for k in range(1, len(pv)):
            leg[pv[k][3]] = abs(pv[k][3] / pv[k - 1][3] - 1) * 100

    def buf(x):
        b = x * bpct / 100 if bpct is not None else bpts
        if vleg is not None and leg.get(x, 99) < vleg:
            b += x * vbuf / 100
        return b
    used_T = used_B = None
    pos, ent, ei, be_on = 0, 0.0, 0, False
    tr = []; cur = None

    def close(i, px, why):
        nonlocal pos
        tr.append((cur[0], cur[1], cur[2], idx[i], px, why)); pos = 0

    def open_(i, side, px):
        nonlocal pos, ent, ei, be_on, cur
        pos, ent, ei, be_on = side, px, i, False; cur = (idx[i], side, px)

    def day_stop(i):
        stop = ent * (1 - pos * day_sl / 100)
        if (pos > 0 and l[i] <= stop) or (pos < 0 and h[i] >= stop):
            side = pos; close(i, stop, "Entry-day SL")
            if sar == "any":
                open_(i, -side, stop)          # reversed trade: its own stop is checked from the next day
            return True
        return False

    for i in range(1, n):
        top, bot = T[i - 1], B[i - 1]
        buy = top + buf(top) if not np.isnan(top) and (not use_once or top != used_T) else np.nan
        sell = bot - buf(bot) if not np.isnan(bot) and (not use_once or bot != used_B) else np.nan
        if pos != 0 and i > ei:
            prot = ent * (1 - pos * max_sl / 100)
            if pos > 0 and not np.isnan(bot):
                prot = max(prot, bot - buf(bot))
            if pos < 0 and not np.isnan(top):
                prot = min(prot, top + buf(top))
            if be_on:
                prot = max(prot, ent) if pos > 0 else min(prot, ent)
            if (pos > 0 and l[i] <= prot) or (pos < 0 and h[i] >= prot):
                px = min(o[i], prot) if pos > 0 else max(o[i], prot)
                is_sys = (pos > 0 and not np.isnan(sell) and abs(prot - sell) < 1e-6) or (pos < 0 and not np.isnan(buy) and abs(prot - buy) < 1e-6)
                side = pos
                close(i, px, "System point" if is_sys else ("Breakeven" if be_on else "Max SL"))
                if is_sys or sar == "any":
                    if side > 0:
                        used_B = bot
                    else:
                        used_T = top
                    lvl = px
                    gapped = gap is not None and abs(o[i] - prot) / prot * 100 > gap and px != prot
                    if not gapped:
                        open_(i, -side, px); day_stop(i)
                continue
            if be is not None:
                fav = (h[i] - ent) / ent * 100 if pos > 0 else (ent - l[i]) / ent * 100
                if fav >= be:
                    be_on = True
            continue
        if pos != 0:
            continue
        go_l = not np.isnan(buy) and h[i] >= buy
        go_s = not np.isnan(sell) and l[i] <= sell
        if go_l and go_s:
            go_l = abs(o[i] - buy) <= abs(o[i] - sell); go_s = not go_l
        if go_l:
            used_T = top
            if gap is not None and o[i] > buy and (o[i] - buy) / buy * 100 > gap:
                continue
            open_(i, 1, max(o[i], buy)); day_stop(i)
        elif go_s:
            used_B = bot
            if gap is not None and o[i] < sell and (sell - o[i]) / sell * 100 > gap:
                continue
            open_(i, -1, min(o[i], sell)); day_stop(i)
    return pd.DataFrame(tr, columns=["ed", "side", "entry", "xd", "exit", "why"])


def score(t, course, days):
    w = t[(t.ed >= course.date.min() - pd.Timedelta(days=3)) & (t.ed <= course.date.max() + pd.Timedelta(days=3))]
    pos = {d: k for k, d in enumerate(days)}
    used = set(); em = xm = 0
    for r in course.itertuples():
        side = 1 if r.side == "B" else -1
        best = None
        for k, a in w[w.side == side].iterrows():
            if k in used:
                continue
            dd = abs(pos.get(a.ed, -99) - pos.get(r.date, 99))
            if dd <= 1 and abs(a.entry / r.entry - 1) <= 0.005:
                cand = (dd, abs(a.entry - r.entry), k)
                best = cand if best is None or cand < best else best
        if best:
            used.add(best[2]); em += 1
            if abs(w.loc[best[2]].exit / r.exit - 1) <= 0.005:
                xm += 1
    pts = ((w.exit - w.entry) * w.side).sum()
    return em, xm, len(w), pts


def pts_between(t, a, b):
    z = t[(t.ed >= pd.Timestamp(a)) & (t.ed <= pd.Timestamp(b))]
    return float(((z.exit - z.entry) * z.side).sum()), len(z)


def main():
    course = pd.read_csv(sys.argv[1], parse_dates=["date"])
    d = pd.read_csv(FUT, parse_dates=["Date"]).set_index("Date")[["Open", "High", "Low", "Close"]]
    d = d[d.index >= "2011-06-01"]
    days = list(d.index)
    grid = dict(buf=[("pts", 0), ("pts", 25), ("pts", 50), ("pct", 0.25), ("pct", 0.5)], vleg=[None, 2, 3, 4], vbuf=[0.5, 1.0],
                use_once=[True, False], sar=["sys", "any"], max_sl=[2.0, 3.0], be=[2.0, None], gap=[1.0, None])
    rows = []
    keys = list(grid)
    for combo in itertools.product(*grid.values()):
        P = dict(zip(keys, combo))
        if P["vleg"] is None and P["vbuf"] != 0.5:
            continue
        kw = dict(bpts=P["buf"][1] if P["buf"][0] == "pts" else 0, bpct=P["buf"][1] if P["buf"][0] == "pct" else None, vleg=P["vleg"],
                  vbuf=P["vbuf"], use_once=P["use_once"], sar=P["sar"], max_sl=P["max_sl"], be=P["be"], gap=P["gap"])
        t = sim(d, **kw)
        em, xm, nw, pw = score(t, course, days)
        pre, npre = pts_between(t, "2012-01-01", "2019-06-07")
        post, npost = pts_between(t, "2022-07-01", "2026-12-31")
        rows.append(dict(**{k: (f"{v[0]} {v[1]}" if k == "buf" else v) for k, v in P.items()}, entries=em, exits=xm, trades=nw, pts=round(pw),
                         pre_2012_19=round(pre), post_2022_26=round(post)))
    R = pd.DataFrame(rows)
    R["score"] = R.entries + R.exits - 0.25 * (R.trades - len(course)).abs()
    R = R.sort_values("score", ascending=False)
    pd.set_option("display.width", 250)
    live = R[(R.buf == "pts 25") & R.vleg.isna() & R.use_once & (R.sar == "sys") & (R.max_sl == 2) & (R.be == 2) & (R.gap == 1)]
    print("LIVE RULES:\n" + live.to_string(index=False))
    print(f"\nTOP 25 of {len(R)} (course: {len(course)} trades, {course.points.sum():,.0f} pts):\n" + R.head(25).to_string(index=False))
    R.to_csv(os.environ.get("OUT", "fit_results.csv"), index=False)


if __name__ == "__main__":
    main()
