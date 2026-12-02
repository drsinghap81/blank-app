"""Shared engine for the 5-stock baskets (3 Dec 2026, Amritpal: "I want to start of 5 stock basket that will be rebalanced monthly.
Apply for all markets" -> both options, paper + an ON button).

  A  build_a(): per group (industry / sector / theme) the 5 strongest liquid stocks by 6-month return, re-picked at every month-end;
     the basket line = their equal-weight daily return (clipped +/-20%) minus 0.4% x turnover; the live stock systems run on that
     line (tf921_long_base_test.trades_for 'live': base 12-23 months -> Cup 9/21, 24+ -> Momentum). Same as tools/strength_baskets.py
     theme-5str / ind-5str (India test 2010+: themes +18.2%/yr -7%, industries +9.9% -11%, 5 slots; claude/basket-size-5-to-25-test.md).
  B  build_b(): the 5 strongest liquid stocks of the WHOLE market by 6-month return, held all the time, re-picked at every month-end
     (equal weight, 0.4% x turnover). Backtest = the same line from 2010 (today's listed stocks: survivorship flatters it).
Both write rows / charts in the format the app's Baskets page already reads (strength_baskets.json)."""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, "research"))
import tf921_long_base_test as TL  # noqa: E402

TL.KEEP_OPEN = True; TL.MINV, TL.COST = 0, 0.004
FRESH = (-3.0, 5.0)
TURN = 0.004


def slug(s):
    return "".join(ch if ch.isalnum() else "-" for ch in str(s).lower()).strip("-")


def month_ends(C):
    me = list(C.groupby(C.index.to_period("M")).tail(1).index)
    if me[-1] != C.index[-1]:
        me.append(C.index[-1])
    return me


def r2(v):
    return [None if (z is None or (isinstance(z, float) and np.isnan(z))) else round(float(z), 2) for z in v]


def strength_frame(C, bench=None):
    """3 Dec 2026 (Amritpal: "not picking a high return stock but picking the ones what are good on strength" -> RS + stage 2 + 30-wk up):
    score = Mansfield RS (stock / index vs its own 52-week average), kept only in stage 2 (close above a rising 30-week ~ 150-day
    average) and with RS above zero. No index -> the equal-weight market line."""
    if bench is None:
        idx = (1 + (C / C.shift(1) - 1).clip(-0.2, 0.2).mean(axis=1).fillna(0)).cumprod()
    else:
        idx = pd.Series(bench).reindex(C.index).ffill()
    rel = C.div(idx, axis=0); mrs = rel / rel.rolling(250, min_periods=200).mean() - 1
    s150 = C.rolling(150, min_periods=120).mean(); st2 = (C > s150) & (s150 > s150.shift(20))
    return mrs.where(st2 & (mrs > 0))


def cross_pick(LQ, SC, d, groups, N=5, skip=0):
    """the strongest stocks by SC (strength_frame) across all groups, at most one per group (a pick blocks every group it belongs to);
    skip=0 -> picks 1-5, skip=5 -> picks 6-10."""
    of = {}
    for g, cols in groups.items():
        for c in cols:
            of.setdefault(c, set()).add(g)
    sc = SC.loc[d]; ok = LQ.loc[d] & sc.notna(); cand = sc[ok].sort_values(ascending=False)
    used, out = set(), []
    for s_ in cand.index:
        gs = of.get(s_)
        if not gs or gs & used:
            continue
        out.append(s_); used |= gs
        if len(out) >= N + skip:
            break
    return out[skip:skip + N]


def line(C, R1, LQ, LK, cols, me, N=5, RO=None, RH=None, RL=None, groups=None, skip=0):
    """monthly re-picked equal-weight line over `cols` -> (ret series, picks {first day: members}, o/h/l ratios).
    groups: cross-group basket (cross_pick) instead of the top N of `cols`."""
    ret = pd.Series(0.0, index=C.index); prev = set(); picks = {}; gaps = []
    ro, rh, rl = (pd.Series(np.nan, index=C.index) for _ in range(3))
    for i, d in enumerate(me[:-1]):
        if groups is not None:
            pick = cross_pick(LQ, line.SC, d, groups, N, skip)
        else:
            lk = LK.loc[d, cols]; ok = LQ.loc[d, cols] & lk.notna()
            pick = list(lk[ok].sort_values(ascending=False).head(N).index)
        if len(pick) < N:
            if picks:
                gaps.append(d)                                  # a month the basket could not be formed (its line goes flat)
            continue
        seg = (C.index > d) & (C.index <= me[i + 1]); fd = C.index[seg]
        ret[seg] = R1.loc[seg, pick].mean(axis=1).fillna(0)
        if RO is not None:
            ro[seg] = RO.loc[seg, pick].mean(axis=1); rh[seg] = RH.loc[seg, pick].mean(axis=1); rl[seg] = RL.loc[seg, pick].mean(axis=1)
        if len(fd):
            ret[fd[0]] -= TURN * (1.0 if not prev else len(set(pick) - prev) / len(pick)); picks[fd[0]] = pick
        prev = set(pick)
    # the pick for the coming month (made at the last completed month-end) - what to hold now
    line.gaps = gaps
    return ret, picks, ro, rh, rl


def frames(C, O, H, L):
    R1 = (C / C.shift(1) - 1).clip(-0.2, 0.2); Cp = C.shift(1)
    RO, RH, RL = ((D_.reindex(C.index) / Cp).clip(0.8, 1.2) for D_ in (O, H, L))
    return R1, RO, RH, RL


XTIERS = 8
XNAME = {"theme": "themes", "ind": "industries", "sector": "sectors"}


def build_a(C, O, H, L, LQ, GS, variants, reg, cdir, start, log, mkt_label="", clear=True, bench=None):
    """GS = {group-set name: {group: [symbols]}}, variants = [(name, set)] -> rows, hist, log (updated), books.
    A set "x-<set>" = cross-group baskets: the 5 strongest stocks on RS + stage 2 (strength_frame), one per group (and the next 5)."""
    R1, RO, RH, RL = frames(C, O, H, L); LK = C / C.shift(126) - 1; me = month_ends(C)
    if any(gs_.startswith("x-") for _, gs_ in variants):
        line.SC = strength_frame(C, bench)
    os.makedirs(cdir, exist_ok=True)
    if clear:
        for f in os.listdir(cdir):
            os.remove(os.path.join(cdir, f))
    rows, hist = [], []; last = C.index[-1]; LINES = {}
    for vname, gset in variants:
        if gset.startswith("x-"):
            base = gset[2:]; GG = {g: [c for c in v if c in C.columns] for g, v in GS[base].items()}
            # 3 Dec 2026 (Amritpal: "keep these whenever they trigger and proceed on to next in the ranks and continue till we have a few
            # baskets"): rank tiers 1-5, 6-10 ... 36-40 of the strong list, each its own basket and chart
            items = {f"Strong across {XNAME.get(base, base)} · {k * 5 + 1}-{k * 5 + 5}": (GG, k * 5) for k in range(XTIERS)}
        else:
            items = {g: (None, 0) for g in GS[gset]}
        for g, (GG_, skip) in items.items():
            cols = list(C.columns) if GG_ is not None else [c for c in GS[gset][g] if c in C.columns]
            if len(cols) < 6:
                continue
            ret, picks, ro, rh, rl = line(C, R1, LQ, LK, cols, me, 5, RO, RH, RL, groups=GG_, skip=skip)
            if not picks or (GG_ is None and any(g_ >= C.index[-1] - pd.DateOffset(years=3) for g_ in line.gaps)):   # strong-across: a gap = too few strong stocks -> flat (cash)
                continue                                        # 3 Dec 2026: skip groups that lacked 5 liquid stocks in the last 3 years
            first = min(picks); lv = 100 * (1 + ret[ret.index >= first]).cumprod()
            x = pd.DataFrame({"O": lv, "H": lv, "L": lv, "C": lv, "V": 1e12})
            if ro.notna().any():                                # 3 Dec 2026 (Amritpal: "yellow line has not crossed previous 2025 cup ATH"):
                pv0 = lv.shift(1)                               # the systems use the basket's candle highs (members' average high), like
                o0, h0, l0 = (pv0 * ro).fillna(lv), (pv0 * rh).fillna(lv), (pv0 * rl).fillna(lv)       # a stock's wicks, not only its closes
                x = pd.DataFrame({"O": o0, "H": pd.concat([o0, h0, lv], axis=1).max(axis=1), "L": pd.concat([o0, l0, lv], axis=1).min(axis=1), "C": lv, "V": 1e12})
            x = x.reindex(lv.index)                             # 3 Dec 2026: only the line's own days (the o/h/l frames span the whole data)
            if len(x) < 400:
                continue
            bid = f"{slug(g)}--{vname}"; LINES[bid] = lv
            T = pd.DataFrame(TL.trades_for(bid, x, reg, "live"))
            if len(T):
                T = T[((T.sys == "tf") & (T.v == "B")) | ((T.sys == "mom") & (T.v == "C"))]
            mon = pd.DataFrame({"max": x.H.resample("ME").max(), "last": x.C.resample("ME").last()}); mc, mh = mon["last"].to_numpy(), mon["max"].to_numpy()
            k = len(mon) - 1; am = int(np.argmax(mc[:k])) if k > 0 else 0
            base = k - am; trig = float(mh[am]); athc = float(mc[am])
            wk = x.C.resample("W-FRI").last(); s30 = wk.rolling(30).mean()
            wk_ok = bool(len(wk) > 34 and wk.iloc[-2] > s30.iloc[-2] and s30.iloc[-2] > s30.iloc[-6])
            e9, e21 = x.C.ewm(span=9, adjust=False).mean(), x.C.ewm(span=21, adjust=False).mean()
            close = float(x.C.iloc[-1]); sysk = "Cup 9/21" if base < 24 else "Momentum"
            op = T[T.open] if len(T) else T
            if len(op):
                o = op.sort_values("d").iloc[-1]
                st = dict(state="live", system="Cup 9/21" if o.sys == "tf" else "Momentum", since=str(o.d.date()), entry=round(float(o.e), 2),
                          ret=round(float(o.ret) * 100, 1), base_m=int(o.base), buy_now=bool(FRESH[0] <= float(o.ret) * 100 <= FRESH[1]))
            elif base >= 12 and wk_ok:
                st = dict(state="wait", system=sysk, base_m=int(base), trigger=round(trig, 2), gap=round((trig / close - 1) * 100, 1))
            else:
                st = dict(state="none", base_m=int(base), why="base under 12 months" if base < 12 else "below a rising 30-week average")
            mem = picks[max(picks)]
            # 3 Dec 2026 (Amritpal: "add how much to buy as per risk reward"): the system's stop on the basket line - Momentum: the
            # 30-week average (exit on a weekly close below it); Cup 9/21: EMA 21 (exit when EMA 9 closes under it). Risk is measured
            # from today's close for a live basket and from the trigger for a waiting one (at least 4%, like the stock systems' adds).
            _sys = st.get("system")
            if _sys:
                _stop = float(s30.iloc[-1]) if _sys == "Momentum" else float(e21.iloc[-1])
                _ref = float(st.get("trigger") or close) if st["state"] == "wait" else close
                st["stop"] = round(_stop, 2); st["risk_pct"] = round(max((_ref - _stop) / _ref * 100, 4.0), 1) if _ref > 0 else None
            rows.append(dict(id=bid, group=g, variant=vname, close=round(close, 2), e921=bool(e9.iloc[-1] > e21.iloc[-1]), up30=wk_ok,
                             ath_close=round(athc, 2), ath_high=round(trig, 2), ath_month=str(mon.index[am].date())[:7], off_ath=round((close / athc - 1) * 100, 1),
                             r6=round(float(x.C.iloc[-1] / x.C.iloc[-127] - 1) * 100, 1) if len(x) > 127 else None,
                             spark=r2(x.C.iloc[-260::5]),
                             members=mem, px=[round(float(C[m_].dropna().iloc[-1]), 2) if C[m_].notna().any() else None for m_ in mem], n_signals=int(len(T)), **st))
            for t in (T.itertuples() if len(T) else []):
                if t.d >= pd.Timestamp("2010-01-01"):
                    hist.append(dict(id=bid, group=g, variant=vname, system="Cup 9/21" if t.sys == "tf" else "Momentum", d=str(t.d.date()),
                                     dx=None if t.open else str(t.dx.date()), open=bool(t.open), ret=round(float(t.ret) * 100, 2), base_m=int(t.base),
                                     members=picks[max(p for p in picks if p <= t.d)][:20]))
                if t.d >= start:
                    key = f"{bid}|{t.d.date()}"
                    e = log["trades"].get(key) or dict(id=bid, group=g, variant=vname, system="Cup 9/21" if t.sys == "tf" else "Momentum", d=str(t.d.date()),
                                                         entry=round(float(t.e), 2), members=picks[max(p for p in picks if p <= t.d)])
                    e.update(ret=round(float(t.ret) * 100, 2), open=bool(t.open), dx=None if t.open else str(t.dx.date()), exit=None if t.open else round(float(t.x), 2))
                    log["trades"][key] = e
            pv = lv.shift(1)
            K = pd.DataFrame({"o": (pv * ro).fillna(lv), "h": (pv * rh).fillna(lv), "l": (pv * rl).fillna(lv), "c": lv}, index=lv.index)
            K["h"] = K[["o", "h", "c"]].max(axis=1); K["l"] = K[["o", "l", "c"]].min(axis=1)
            KW = K.resample("W-FRI").agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()
            dd = x.iloc[-520:]; kd = K.iloc[-520:]
            mk = [dict(t=str(t.d.date()), k="buy", s="9/21" if t.sys == "tf" else "Mom") for t in (T.itertuples() if len(T) else [])]
            mk += [dict(t=str(t.dx.date()), k="sell") for t in (T.itertuples() if len(T) else []) if not t.open]
            json.dump(dict(id=bid, group=g, variant=vname, d=dict(t=[str(z.date()) for z in dd.index], o=r2(kd.o), h=r2(kd.h), l=r2(kd.l), c=r2(dd.C),
                                                              e9=r2(e9.iloc[-520:]), e21=r2(e21.iloc[-520:])),
                           w=dict(t=[str(z.date()) for z in wk.index], o=r2(KW.o.reindex(wk.index)), h=r2(KW.h.reindex(wk.index)), l=r2(KW.l.reindex(wk.index)),
                                  c=r2(wk), s30=r2(s30)), ath_close=round(athc, 2), ath_high=round(trig, 2), ath_month=str(mon.index[am].date())[:7], marks=mk),
                      open(os.path.join(cdir, bid + ".json"), "w"), separators=(",", ":"))
    books = {}
    for vname, _g in variants:
        books[vname] = book_daily(hist, vname, LINES, first=max(pd.Timestamp("2010-01-01"), C.index[0] + pd.Timedelta(days=400)))
    order = {"live": 0, "wait": 1, "none": 2}
    rows.sort(key=lambda r: (order[r["state"]], r.get("gap", 99) if r["state"] == "wait" else -(r.get("ret") or 0)))
    return rows, sorted(hist, key=lambda h: h["d"], reverse=True), log, books


def book_daily(hist, vname, lines, slots=5, first=pd.Timestamp("2010-01-01")):
    """3 Dec 2026: the slot book valued EVERY DAY on the basket lines (an open trade's dip counts), 0.2% a side.
    Trades taken in entry order while a slot is free; each takes 1/slots of the book's value on its entry day."""
    H = sorted([h for h in hist if h["variant"] == vname and h["id"] in lines and pd.Timestamp(h["d"]) >= first], key=lambda h: (h["d"], h["id"]))
    if not H:
        return dict(cagr=0.0, worst=0.0, trades=0, signals=0, win=0, avg=0.0, total=0.0, years={}, slots=slots, start=str(first.date()))
    days = sorted(set().union(*[set(lines[h["id"]].index) for h in H])); days = pd.DatetimeIndex([d for d in days if d >= first])
    L = pd.DataFrame({k: lines[k] for k in {h["id"] for h in H}}).reindex(days).ffill()
    ent = {}
    for h in H:
        ent.setdefault(pd.Timestamp(h["d"]), []).append(h)
    cash = 1.0; pos = []; eq = []; taken = []
    for d in days:
        for p_ in [p_ for p_ in pos if p_["dx"] is not None and p_["dx"] <= d]:
            cash += p_["u"] * L.at[p_["dx"], p_["id"]] * 0.998; pos.remove(p_)
        val = cash + sum(p_["u"] * L.at[d, p_["id"]] for p_ in pos)
        for h in ent.get(d, []):
            if len(pos) < slots and np.isfinite(L.at[d, h["id"]]):
                amt = min(val / slots, cash); cash -= amt
                pos.append(dict(id=h["id"], u=amt * 0.998 / L.at[d, h["id"]], dx=pd.Timestamp(h["dx"]) if h["dx"] else None)); taken.append(h)
        eq.append(cash + sum(p_["u"] * L.at[d, p_["id"]] for p_ in pos))
    e = pd.Series(eq, index=days); yrs = max((days[-1] - first).days / 365.25, 1)
    ys = e.resample("YE").last(); yr = {str(k.year): round(float(v / pv - 1) * 100, 1) for k, v, pv in zip(ys.index, ys.values, np.r_[1.0, ys.values[:-1]])}
    return dict(cagr=round(float(e.iloc[-1] ** (1 / yrs) - 1) * 100, 1), worst=round(float((e / e.cummax() - 1).min()) * 100, 1), trades=len(taken), signals=len(H),
                win=round(100 * sum(1 for h in taken if h["ret"] > 0) / max(1, len(taken))), avg=round(sum(h["ret"] for h in taken) / max(1, len(taken)), 1),
                total=round(float(e.iloc[-1] - 1) * 100, 1), years=yr, slots=slots, start=str(first.date()), daily=True,
                curve=r2((e.resample("ME").last() * 100).values), curve_t=[str(z.date())[:7] for z in e.resample("ME").last().index])


def book(hist, vname, last, slots=5, first=pd.Timestamp("2010-01-01")):
    H = sorted([h for h in hist if h["variant"] == vname], key=lambda h: (h["d"], h["id"]))
    eq = 1.0; peak = 1.0; mdd = 0.0; op = []; curve = {}; taken = []
    for h in H:
        d = h["d"]
        for o in sorted([o for o in op if (o[0] or "9999") <= d], key=lambda o: o[0]):
            eq += o[1]; peak = max(peak, eq); mdd = min(mdd, eq / peak - 1); curve[o[0]] = eq
        op = [o for o in op if (o[0] or "9999") > d]
        if len(op) < slots:
            op.append((h["dx"], eq * h["ret"] / 100 / slots)); taken.append(h)
    for o in sorted(op, key=lambda o: o[0] or "9999"):
        eq += o[1]; peak = max(peak, eq); mdd = min(mdd, eq / peak - 1); curve[o[0] or str(last.date())] = eq
    yrs = max((last - first).days / 365.25, 1)
    ys = {}
    for dd_, v in sorted(curve.items()):
        ys[dd_[:4]] = v
    yr = {}; pv = 1.0
    for y in sorted(ys):
        yr[y] = round((ys[y] / pv - 1) * 100, 1); pv = ys[y]
    return dict(cagr=round((eq ** (1 / yrs) - 1) * 100, 1), worst=round(mdd * 100, 1), trades=len(taken), signals=len(H),
                win=round(100 * sum(1 for h in taken if h["ret"] > 0) / max(1, len(taken))), avg=round(sum(h["ret"] for h in taken) / max(1, len(taken)), 1),
                total=round((eq - 1) * 100, 1), years=yr, slots=slots, start=str(first.date()))


def paper_a(log, variants, start, slots=5):
    """paper book from `start`: the A-basket trades in entry order, 5 slots x 20%"""
    E = sorted([e for e in log["trades"].values() if e["variant"] in variants and e["d"] >= str(start.date())], key=lambda e: (e["d"], e["id"]))
    held = []
    for e in E:
        held = [h for h in held if h["open"] or (h["dx"] or "") > e["d"]]
        e["taken"] = len(held) < slots
        if e["taken"]:
            held.append(e)
    tk = [e for e in E if e.get("taken")]
    return dict(start=str(start.date()), slots=slots, trades=len(E), taken=len(tk), open=sum(1 for e in tk if e["open"]),
                ret=round(sum(e["ret"] for e in tk) / slots, 2), list=[dict(id=e["id"], group=e["group"], system=e["system"], d=e["d"], dx=e.get("dx"),
                                                                            ret=e["ret"], open=e["open"], members=e["members"]) for e in tk][-20:])


def build_b(C, LQ, start, names=None, bench=None):
    """B: the whole market's 5 strongest (6-month return), held all the time, re-picked monthly."""
    R1 = (C / C.shift(1) - 1).clip(-0.5, 0.5); LK = C / C.shift(126) - 1; me = month_ends(C)
    ret, picks, *_ = line(C, R1, LQ, LK, list(C.columns), me, 5)
    if not picks:
        return None
    first = max(min(picks), pd.Timestamp("2010-01-01"))
    r = ret[ret.index >= first]; eq = (1 + r).cumprod()

    def stats(a):
        z = r[r.index >= a]
        if len(z) < 60:
            return None
        e = (1 + z).cumprod(); yrs = max((z.index[-1] - z.index[0]).days / 365.25, 0.25)
        return dict(cagr=round(float(e.iloc[-1] ** (1 / yrs) - 1) * 100, 1), worst=round(float((e / e.cummax() - 1).min()) * 100, 1), start=str(z.index[0].date()))
    last = C.index[-1]
    ys = (1 + r).groupby(r.index.year).prod() - 1
    # the 5 to hold now = the pick at the last completed month-end
    d_now = max(d for d in me if d.to_period("M") < last.to_period("M"))       # the pick made at the last completed month-end
    lk = LK.loc[d_now]; ok = LQ.loc[d_now] & lk.notna(); hold = list(lk[ok].sort_values(ascending=False).head(5).index)
    def mtd(s):
        a_, b_ = C[s].dropna(), C[s].loc[:d_now].dropna()
        return round(float(a_.iloc[-1] / b_.iloc[-1] - 1) * 100, 1) if len(a_) and len(b_) else None
    mem = [dict(symbol=s, name=str((names or {}).get(s, s)), r6=round(float(lk[s]) * 100, 1), px=round(float(C[s].dropna().iloc[-1]), 2), mtd=mtd(s)) for s in hold]
    nxt = last + pd.offsets.MonthEnd(0)                                          # re-picked at this month's last close
    pap = eq[eq.index >= start]
    bst = None
    if bench is not None:
        b = bench.reindex(r.index).ffill(); br = b.pct_change().fillna(0)
        bst = dict(cagr=round(float(((1 + br).prod()) ** (1 / max((r.index[-1] - r.index[0]).days / 365.25, 1)) - 1) * 100, 1),
                   worst=round(float(((1 + br).cumprod() / (1 + br).cumprod().cummax() - 1).min()) * 100, 1))
    curve = eq.resample("ME").last()
    return clean(dict(members=mem, picked=str(d_now.date()), next_rebalance=str(nxt.date()),
                since2010=stats(first), since2019=stats(pd.Timestamp("2019-01-01")), last2y=stats(last - pd.DateOffset(years=2)),
                years={str(k): round(float(v) * 100, 1) for k, v in ys.items()}, bench=bst,
                curve=dict(t=[str(z.date())[:7] for z in curve.index], v=r2(curve.values * 100)),
                paper=dict(start=str(start.date()), ret=round((float(pap.iloc[-1] / pap.iloc[0]) - 1) * 100, 2) if len(pap) > 1 else 0.0),
                rule="The 5 strongest liquid stocks of the whole market by 6-month return, equal weight, held all the time; swapped at each month-end (0.4% cost x turnover)."))


def clean(o):
    """no NaN / inf in the JSON (a single NaN makes the whole file unreadable in the browser)"""
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, (float, np.floating)):
        return None if not np.isfinite(o) else float(o)
    if isinstance(o, np.integer):
        return int(o)
    return o
