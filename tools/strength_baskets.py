"""Strength baskets - paper tracking (2 Dec 2026, Amritpal: "yes paper track, make such baskets as of today that are on both systems
with different combination of stocks. I want to see their charts with 9/21 ema and ATH markings").
Test: claude/rule-baskets-walk-forward-test.md (tools/research/rule_baskets_test.py) - best walk-forward setting 6-month strength,
top 20 per sector, 3 slots: 2010-18 +6.7%/yr -4%, 2019-26 +15.1%/yr -4% (23 signals), last 2 years -2.2%.

Each night after the NSE close:
  baskets  : per NSE sector with 15+ stocks (sector_weights.nse_members) and the whole market, three combinations -
             6m-top20 (the tested pick), 12m-top20, 12m-top10: at each month-end the top N liquid stocks (>= Rs 2 cr/day) by
             6 / 12-month return; the basket line = their equal-weight daily return over the next month (clipped +/-20%) minus
             0.4% x turnover (index 100 at the start).
  systems  : the live rules on that line (research/tf921_long_base_test.trades_for 'live'): base 12-23 months -> Cup 9/21
             (close above all highs, buy next day above + 0.15%, exit daily EMA9 < EMA21); 24+ -> Momentum (close above the ATH
             month's high, buy next day above + 0.15%, exit weekly close below the 30-week SMA); above a rising 30-week SMA.
  state    : live (open trade) / waiting (base >= 12 months, above a rising 30-week SMA, how far below the ATH-month high) / none.
  paper    : trades that open from 2 Dec 2026 are logged with the members at entry (data/scan/strength_baskets_log.json); paper book
             = the 6m-top20 baskets, 3 slots x 33%; the other combinations are tracked trade by trade.
Output: data/scan/strength_baskets.json + data/scan/sbasket_charts/<id>.json (daily line + EMA 9 / 21, weekly + 30-week SMA,
ATH close, ATH-month high, trade markers). Watch / paper only - no orders."""
import json
import os
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "research"))
import ath_confirm_test as AC  # noqa: E402
import tf921_long_base_test as TL  # noqa: E402
import basket5 as B5  # noqa: E402
from sector_weights import nse_members  # noqa: E402

ROOT = os.path.join(HERE, ".."); OUT = os.path.join(ROOT, "data", "scan", "strength_baskets.json")
LOG = os.path.join(ROOT, "data", "scan", "strength_baskets_log.json"); CDIR = os.path.join(ROOT, "data", "scan", "sbasket_charts")
START = pd.Timestamp("2026-12-02"); PAPER = "6m-top20"; SLOTS = 3
VARIANTS = [("6m-top20", 126, 20, "sector"), ("12m-top20", 252, 20, "sector"), ("12m-top10", 252, 10, "sector"),
            # 2 Dec 2026 (Amritpal: "If you club 4-5 of them into a basket" -> "Show me all such for each month in app, and shortlist ... what
            # are now available to trade"; claude/small-industry-theme-baskets-test.md): the 5 strongest stocks (6-month return) per Nifty
            # theme / NSE industry. Test 2019-26, 5 slots: theme +32.9%/yr -2.5% (35 signals), industry +17.9% -7.5% (53); last 2 years flat.
            ("theme-5str", 126, 5, "theme"), ("ind-5str", 126, 5, "ind"),
            # 2 Dec 2026 (Amritpal, after the TradingView formula chart differed: "No I need baskets that satisfy monthly cup ath and 9/21"):
            # FIXED baskets - each theme's / industry's 5 most-traded liquid stocks today, held as TradingView draws a formula (each stock / its
            # price today, averaged x 100; no re-picks, no rebalancing), so the app chart and the TradingView chart are the same line. The
            # systems run on that line. History uses today's members (hindsight / survivorship) - read the past trades with that in mind.
            ("theme-5lead", 0, 5, "theme"), ("ind-5lead", 0, 5, "ind")]
XVAR = [("x-theme", "x-theme"), ("x-ind", "x-ind")]
FRESH = (-3.0, 5.0)   # a live basket is "buy now" while it is within -3% / +5% of its entry (the stock systems' late-entry window)
TL.KEEP_OPEN = True; TL.MINV, TL.COST = 0, 0.004


def slug(s):
    return "".join(ch if ch.isalnum() else "-" for ch in s.lower()).strip("-")


def main():
    nif = yf.download("^NSEI", start="2005-01-01", auto_adjust=True, progress=False)["Close"].squeeze()
    reg = (nif > nif.rolling(200).mean()).to_dict()
    P = AC.load()
    C = pd.DataFrame({s: x.C for s, x in P.items()}).sort_index(); V = pd.DataFrame({s: x.V for s, x in P.items()}).reindex(C.index)
    C = C[C.index >= "2006-01-01"]
    # 3 Dec 2026: Yahoo sometimes has the latest day for only part of the list -> every basket got a flat last candle (2 Dec). Drop
    # trailing days that have under 80% of the usual number of stocks (they come back complete the next night).
    _cnt = C.notna().sum(axis=1)
    while len(C) > 300 and _cnt.iloc[-1] < 0.8 * _cnt.iloc[-21:-1].median():
        print(f"R| dropped partial day {C.index[-1].date()}: {int(_cnt.iloc[-1])} stocks vs {int(_cnt.iloc[-21:-1].median())}", flush=True)
        C = C.iloc[:-1]; _cnt = _cnt.iloc[:-1]
    from session import drop_partial                    # 2 Dec 2026: a run during NSE hours must not use today's unfinished bar
    C = drop_partial(C, "NSE"); V = V.reindex(C.index)
    LQ = ((C * V).rolling(60, min_periods=40).median() >= 2e7).fillna(False)
    R1 = (C / C.shift(1) - 1).clip(-0.2, 0.2)
    # 2 Dec 2026 (Amritpal: "Show me candlestick"): basket candles = the members' average open / high / low vs their previous close
    # (an index-style approximation: members' highs and lows don't all happen at the same moment). Chart only; the systems use closes.
    Cp = C.shift(1)
    OD, HD, LD = (pd.DataFrame({s: getattr(x, k) for s, x in P.items()}).reindex(C.index) for k in ("O", "H", "L"))
    RO, RH, RL = ((D_ / Cp).clip(0.8, 1.2) for D_ in (OD, HD, LD))
    VAL_NOW = (C * V).rolling(60, min_periods=40).median().iloc[-1]
    LK = {L: C / C.shift(L) - 1 for L in (126, 252)}
    me = list(C.groupby(C.index.to_period("M")).tail(1).index)
    if me[-1] != C.index[-1]:
        me.append(C.index[-1])
    M, _mc, _u = nse_members(); groups = {k: [s for s in v if s in C.columns] for k, v in M.items()}
    groups = {k: v for k, v in groups.items() if len(v) >= 15}; groups["Whole market"] = list(C.columns)
    G = json.load(open(os.path.join(ROOT, "data", "scan", "group_pulse.json")))
    IND = {r["basic"]: [m["symbol"] for m in r["members"] if m["symbol"] in C.columns] for r in G["nse"]["rows"]}
    th = pd.read_csv(os.path.join(ROOT, "data", "universe", "themes.csv"))
    TH = {k.title().replace("Nifty500", "Nifty 500"): [s for s in g.Symbol if s in C.columns] for k, g in th.groupby("Theme")}
    GS = dict(sector=groups, theme={k: v for k, v in TH.items() if len(v) >= 6}, ind={k: v for k, v in IND.items() if len(v) >= 6})
    os.makedirs(CDIR, exist_ok=True)
    for f in os.listdir(CDIR):
        os.remove(os.path.join(CDIR, f))
    try:
        log = json.load(open(LOG))
    except Exception:  # noqa: BLE001
        log = dict(start=str(START.date()), trades={})
    rows = []; hist = []; last = C.index[-1]; LINES = {}
    for vname, L, N, gset in VARIANTS:
        for g, cols in GS[gset].items():
            ret = pd.Series(0.0, index=C.index); prev = set(); picks = {}; Kfix = None
            ro, rh, rl = (pd.Series(np.nan, index=C.index) for _ in range(3)); gaps = []
            if L == 0:                                          # fixed basket = today's most traded, drawn like a TradingView formula
                okc = [c_ for c_ in cols if bool(LQ[c_].iloc[-1]) and np.isfinite(VAL_NOW.get(c_, np.nan))]
                pick = list(VAL_NOW[okc].sort_values(ascending=False).head(N).index)
                if len(pick) < N:
                    continue
                Cf = C[pick].ffill(limit=5).dropna()
                if len(Cf) < 400:
                    continue
                p0 = Cf.iloc[-1]; lvf = (Cf / p0).mean(axis=1) * 100
                Kfix = pd.DataFrame({k_: (D_[pick].reindex(lvf.index).fillna(Cf) / p0).mean(axis=1) * 100 for k_, D_ in (("o", OD), ("h", HD), ("l", LD))})
                Kfix["c"] = lvf; picks = {lvf.index[0]: pick}
            for i, d in enumerate(me[:-1] if L else []):
                lk = LK[L].loc[d, cols]; ok = LQ.loc[d, cols] & lk.notna()
                pick = list(lk[ok].sort_values(ascending=False).head(N).index)
                if len(pick) < max(5, N // 2):
                    if picks:
                        gaps.append(d)                          # 3 Dec 2026: a month the basket could not be formed (flat line)
                    continue
                seg = (C.index > d) & (C.index <= me[i + 1]); fd = C.index[seg]
                ret[seg] = R1.loc[seg, pick].mean(axis=1).fillna(0)
                ro[seg] = RO.loc[seg, pick].mean(axis=1); rh[seg] = RH.loc[seg, pick].mean(axis=1); rl[seg] = RL.loc[seg, pick].mean(axis=1)
                if len(fd):
                    ret[fd[0]] -= 0.004 * (1.0 if not prev else len(set(pick) - prev) / len(pick)); picks[fd[0]] = pick
                prev = set(pick)
            if not picks or (L and any(g_ >= C.index[-1] - pd.DateOffset(years=3) for g_ in gaps)):
                continue                                        # 3 Dec 2026 (Dairy's flat stretch): skip groups that lacked 5 liquid stocks in the last 3 years
            first = min(picks); lv = Kfix["c"] if Kfix is not None else 100 * (1 + ret[ret.index >= first]).cumprod()
            x = pd.DataFrame({"O": lv, "H": lv, "L": lv, "C": lv, "V": 1e12})
            if ro.notna().any():                                # 3 Dec 2026 (Amritpal: "yellow line has not crossed previous 2025 cup ATH"):
                pv0 = lv.shift(1)                               # the systems use the basket's candle highs (members' average high), like
                o0, h0, l0 = (pv0 * ro).fillna(lv), (pv0 * rh).fillna(lv), (pv0 * rl).fillna(lv)       # a stock's wicks, not only its closes
                x = pd.DataFrame({"O": o0, "H": pd.concat([o0, h0, lv], axis=1).max(axis=1), "L": pd.concat([o0, l0, lv], axis=1).min(axis=1), "C": lv, "V": 1e12})
            if Kfix is not None:                                # fixed baskets: real candles, so the ATH month high is the wick high as on TradingView
                x = pd.DataFrame({"O": Kfix.o, "H": Kfix[["o", "h", "c"]].max(axis=1), "L": Kfix[["o", "l", "c"]].min(axis=1), "C": lv, "V": 1e12})
            x = x.reindex(lv.index)                             # 3 Dec 2026: only the line's own days (the o/h/l frames span the whole data)
            if len(x) < 400:
                continue
            bid = f"{slug(g)}--{vname}"; LINES[bid] = lv
            T = pd.DataFrame(TL.trades_for(bid, x, reg, "live"))
            if len(T):
                T = T[((T.sys == "tf") & (T.v == "B")) | ((T.sys == "mom") & (T.v == "C"))]
            # current setup on the line (same definitions as the engine)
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
                             members=mem, px=[round(float(C[m_].dropna().iloc[-1]), 2) if C[m_].notna().any() else None for m_ in mem], n_signals=int(len(T)),
                             spark=B5.r2(x.C.iloc[-260::5]), **st))
            for t in (T.itertuples() if len(T) else []):            # 2 Dec 2026: full history for the 'till today' view
                if t.d >= pd.Timestamp("2010-01-01"):
                    hist.append(dict(id=bid, group=g, variant=vname, system="Cup 9/21" if t.sys == "tf" else "Momentum", d=str(t.d.date()),
                                     dx=None if t.open else str(t.dx.date()), open=bool(t.open), ret=round(float(t.ret) * 100, 2), base_m=int(t.base),
                                     members=picks[max(p for p in picks if p <= t.d)][:20]))
            # paper log: trades that open from START
            for t in (T.itertuples() if len(T) else []):
                if t.d < START:
                    continue
                key = f"{bid}|{t.d.date()}"
                e = log["trades"].get(key) or dict(id=bid, group=g, variant=vname, system="Cup 9/21" if t.sys == "tf" else "Momentum", d=str(t.d.date()),
                                                     entry=round(float(t.e), 2), members=picks[max(p for p in picks if p <= t.d)])
                e.update(ret=round(float(t.ret) * 100, 2), open=bool(t.open), dx=None if t.open else str(t.dx.date()), exit=None if t.open else round(float(t.x), 2))
                log["trades"][key] = e
            # chart
            pv = lv.shift(1)
            K = Kfix.copy() if Kfix is not None else pd.DataFrame({"o": (pv * ro).fillna(lv), "h": (pv * rh).fillna(lv), "l": (pv * rl).fillna(lv), "c": lv}, index=lv.index)
            K["h"] = K[["o", "h", "c"]].max(axis=1); K["l"] = K[["o", "l", "c"]].min(axis=1)
            KW = K.resample("W-FRI").agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()
            dd = x.iloc[-520:]; kd = K.iloc[-520:]; w = wk; ws = s30      # weekly = full history (every basket trade is on it)
            r2 = lambda v: [None if (z is None or np.isnan(z)) else round(float(z), 2) for z in v]  # noqa: E731
            mk = [dict(t=str(t.d.date()), k="buy", s="9/21" if t.sys == "tf" else "Mom") for t in (T.itertuples() if len(T) else [])]
            mk += [dict(t=str(t.dx.date()), k="sell") for t in (T.itertuples() if len(T) else []) if not t.open]
            json.dump(dict(id=bid, group=g, variant=vname, d=dict(t=[str(z.date()) for z in dd.index], o=r2(kd.o), h=r2(kd.h), l=r2(kd.l), c=r2(dd.C), e9=r2(e9.iloc[-520:]), e21=r2(e21.iloc[-520:])),
                           w=dict(t=[str(z.date()) for z in w.index], o=r2(KW.o.reindex(w.index)), h=r2(KW.h.reindex(w.index)), l=r2(KW.l.reindex(w.index)), c=r2(w), s30=r2(ws)), ath_close=round(athc, 2), ath_high=round(trig, 2),
                           ath_month=str(mon.index[am].date())[:7], marks=mk), open(os.path.join(CDIR, bid + ".json"), "w"), separators=(",", ":"))
    # 3 Dec 2026 (Amritpal: "these are stocks from same theme ... can you also create inter theme basket with same logic too"): cross-group
    # baskets - "Basket chart must break out" + "RS + stage 2 + 30-wk up": the 5 strongest stocks on RS vs Nifty in stage 2, one per
    # theme / industry (and the next 5), re-picked monthly; traded only when the basket's own chart triggers Momentum / Cup 9/21.
    XR, XH, log, XB = B5.build_a(C, OD, HD, LD, LQ, GS, XVAR, reg, CDIR, START, log, clear=False, bench=nif)
    rows += XR; hist += XH
    # paper book: 6m-top20 trades from START, 3 slots x 33%, in entry order
    E = sorted([e for e in log["trades"].values() if e["variant"] == PAPER], key=lambda e: (e["d"], e["id"]))
    eq = 1.0; held = []
    for e in E:
        held = [h for h in held if h["open"] or (h["dx"] or "") > e["d"]]
        e["taken"] = len(held) < SLOTS
        if e["taken"]:
            held.append(e)
    book = dict(start=str(START.date()), slots=SLOTS, variant=PAPER, trades=len(E), taken=sum(1 for e in E if e.get("taken")),
                ret=round(sum(e["ret"] for e in E if e.get("taken")) / SLOTS, 2), open=sum(1 for e in E if e.get("taken") and e["open"]))
    # 2 Dec 2026: what each combination did as a 3-slot book from 2010 (backtest, same rules)
    books = {}
    for vname, _L, _N, _g in VARIANTS:
        H = sorted([h for h in hist if h["variant"] == vname], key=lambda h: (h["d"], h["id"]))
        SL = 5 if _g in ("theme", "ind") else SLOTS          # the theme / industry 5-stock baskets were tested with 5 slots
        eq = 1.0; peak = 1.0; mdd = 0.0; op = []; curve = {}; taken = []
        for h in H:
            d = h["d"]
            for o in sorted([o for o in op if (o[0] or "9999") <= d]):
                eq += o[1]; peak = max(peak, eq); mdd = min(mdd, eq / peak - 1); curve[o[0]] = eq
            op = [o for o in op if (o[0] or "9999") > d]
            if len(op) < SL:
                op.append((h["dx"], eq * h["ret"] / 100 / SL)); taken.append(h)
        for o in sorted(op, key=lambda o: o[0] or "9999"):
            eq += o[1]; peak = max(peak, eq); mdd = min(mdd, eq / peak - 1); curve[o[0] or str(last.date())] = eq
        yrs = max((last - pd.Timestamp("2010-01-01")).days / 365.25, 1)
        ys = {}; prev = 1.0
        for dd_, v in sorted(curve.items()):
            ys[dd_[:4]] = v
        yr = {}; pv = 1.0
        for y in sorted(ys):
            yr[y] = round((ys[y] / pv - 1) * 100, 1); pv = ys[y]
        books[vname] = dict(cagr=round((eq ** (1 / yrs) - 1) * 100, 1), worst=round(mdd * 100, 1), trades=len(taken), signals=len(H),
                            win=round(100 * sum(1 for h in taken if h["ret"] > 0) / max(1, len(taken))), avg=round(sum(h["ret"] for h in taken) / max(1, len(taken)), 1),
                            total=round((eq - 1) * 100, 1), years=yr, slots=SL)
    for vname, _L, _N, _g in VARIANTS:                     # 3 Dec 2026: worst fall from the book valued every day (open-trade dips count)
        if _g in ("theme", "ind"):
            books[vname] = B5.book_daily(hist, vname, LINES)
    books.update(XB)
    order = {"live": 0, "wait": 1, "none": 2}
    rows.sort(key=lambda r: (order[r["state"]], r.get("gap", 99) if r["state"] == "wait" else -(r.get("ret") or 0), r["variant"] != PAPER))
    json.dump(log, open(LOG, "w"), separators=(",", ":"))
    # 3 Dec 2026 (Amritpal: "start of 5 stock basket ... rebalanced monthly. Apply for all markets" -> both options): B = the whole
    # market's 5 strongest, always held (tools/basket5.py), and the A paper book (theme / industry 5-strongest, 5 slots) from 2 Dec.
    try:
        nmx = pd.read_csv(os.path.join(ROOT, "data", "universe", "niftytotalmarket.csv")); NM = dict(zip(nmx.Symbol, nmx["Company Name"]))
    except Exception:  # noqa: BLE001
        NM = {}
    mbk = B5.build_b(C, LQ, pd.Timestamp("2026-12-03"), NM, nif)
    pap5 = B5.paper_a(log, ["theme-5str", "ind-5str", "x-theme", "x-ind"], START)
    for r in rows:
        r["names"] = [NM.get(m, m) for m in r["members"]]
    json.dump(B5.clean(dict(market_basket=mbk, paper5=pap5, generated=datetime.now(timezone.utc).isoformat(timespec="seconds"), asof=str(last.date()), paper=book, books=books,
                   history=sorted(hist, key=lambda h: h["d"], reverse=True),
                   rows=rows, variants=[dict(id=v, months=L // 21, top=N, groups=gs) for v, L, N, gs in VARIANTS],
                   test="Walk-forward (tools/research/rule_baskets_test.py): 6m-top20, 3 slots - 2010-18 +6.7%/yr -4%; 2019-26 +15.1%/yr -4% (23 signals); last 2 years -2.2%. Live stock systems 2019-26 +33%/yr -18%.",
                   note="Paper / watch only. Baskets use today's sector lists; the line's high = its close.")),
              open(OUT, "w"), separators=(",", ":"), allow_nan=False)
    n = {s: sum(1 for r in rows if r["state"] == s) for s in order}
    for k, b in books.items():
        print(f"book {k}: {b['cagr']}%/yr worst {b['worst']}% trades {b['trades']}/{b['signals']} win {b['win']}% avg {b['avg']}% total {b['total']}% years {b['years']}")
    print(f"strength baskets {last.date()}: {len(rows)} baskets, live {n['live']}, waiting {n['wait']}; paper trades {book['trades']}")
    for r in rows[:12]:
        print(" ", r["state"], r["id"], r.get("system"), r.get("since") or r.get("gap"))


if __name__ == "__main__":
    main()
