"""Super tab data: every AustralianSuper Member Direct share / ETF / LIC (data/universe/member_direct.csv) checked against the app's
rules, plus the quarterly basket (30 Nov 2026, Amritpal: "have you incorporated all stocks and ETFs in the app so that shortlisted can be
seen based on systems like ATH close strength pulse etc" -> yes; claude/super-member-direct-sip-basket-test.md).
Per code (Yahoo .AX daily, dividend-adjusted, from 2000):
  mclose   last completed MONTH closed above the all-time high (highest high of all earlier months) after a base of 12+ months
  near     close within 5% of the all-time high (highest high)
  up30     last completed week closed above a RISING 30-week SMA (vs 4 weeks before)
  e921     EMA 9 above EMA 21 (daily)
  r6       6-month return; rs_rank = its rank among all Member Direct codes (100 = strongest)
  pulse    the stock's industry group and its 1-month Pulse (data/scan/asx/group_pulse.json), shares only
  t921     on the ASX 9/21 trend list today (data/scan/asx/trend_scan.json)
  score    mclose 3 + near 1 + up30 2 + e921 1 + pulse >= 60 1, ties by r6
Basket targets (tested, quarterly rebalance): GROWTH IVV 40 / NDQ 20 / STW 25 / GOLD 15 and variants, with today's prices.
Watch only for the shortlist (ASX systems didn't beat the ASX 200; strength picking in super trailed the basket). Writes
data/scan/super_md.json."""
import json
import sys
import os
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
OUT = os.path.join(ROOT, "data", "scan", "super_md.json")
BASKETS = {
    "growth": dict(name="Growth", w={"IVV": 40, "NDQ": 20, "STW": 25, "GOLD": 15},
                   test="2016-25 after tax: +13.9%/yr, worst year -8.0% (Balanced +8.2%/yr, worst -4.8%); beat Balanced in 8 of 10 years"),
    "growth_cash": dict(name="Growth + cash", w={"IVV": 35, "NDQ": 15, "STW": 20, "GOLD": 15, "CASH": 15},
                        test="2016-25 after tax: +12.1%/yr, worst year -6.0%; smoother, about 2 points a year less"),
    "core": dict(name="Core", w={"IVV": 50, "STW": 25, "NDQ": 15, "GOLD": 10}, test="2016-25 after tax: +13.6%/yr, worst year -7.8%"),
    "world": dict(name="World", w={"VGS": 60, "STW": 25, "GOLD": 15}, test="2016-25 after tax: +11.7%/yr, worst year -6.1%"),
    # 2 Dec 2026 (Amritpal: "test a mix of equal proportion for equity debt and gold" -> "Yes add"; claude/super-equity-debt-gold-thirds-test.md)
    "thirds": dict(name="Thirds (shares / cash / gold)", w={"VGS": 34, "CASH": 33, "GOLD": 33},
                   test="from 2016, A$1k a fortnight, after tax: +8.6%/yr, worst fall -9% (Growth +13.6%, -21%); about half the fall for 4-5 points a year less"),
}


POT, RISK = 20000.0, 0.01     # 2 Dec 2026: Member Direct pot A$20k, 1% risk a trade (Amritpal moved A$20k into Member Direct)


def alerts(rows):
    """2 Dec 2026 (Amritpal: "I have invested, notify me when next comes"): a WhatsApp / Telegram message (tools/notify.py) once per event:
      - a Member Direct ETF or share closes a month above its all-time high after a LONG CUP (36+ month base, 30%+ fall)
      - the price then trades above that month's high (the buy trigger), with a size at 1% of the A$20k pot
      - a Member Direct ETF turns live in the Momentum system (monthly ATH, 24+ month base)
    Keys already sent are kept in super_md.json 'alerted'; the first run only records what is already there."""
    try:
        prev = json.load(open(OUT)).get("alerted")
    except Exception:  # noqa: BLE001
        prev = None
    sent = set(prev or []); msgs = []
    for r in rows:
        lc, sy, c = r.get("longcup") or {}, r.get("sys") or {}, r.get("close")
        stop = sy.get("stop") or r.get("sma30w")
        kind = "ETF" if r["type"] == "etf" else r["type"]
        def size(px):
            if not stop or not px or px <= stop:
                return ""
            n = int(POT * RISK / (px - stop))
            return f" Stop {stop:.2f}; 1% of A${POT:,.0f} = {n} units (about A${n * px:,.0f}, min order A$1,500)."
        if lc.get("month"):
            k = f"lc:{r['code']}:{lc['month']}"
            if k not in sent:
                sent.add(k); msgs.append(f"{r['code']} ({kind}) closed {lc['month']} above its all-time high after a {lc.get('base_m')}-month long cup "
                                         f"({lc.get('depth')}%). Buy above {lc.get('trigger'):.2f} (that month's high). Now {c}.")
            if lc.get("hit"):
                k = f"lchit:{r['code']}:{lc['month']}"
                if k not in sent:
                    sent.add(k); far = (c / lc["trigger"] - 1) * 100 if lc.get("trigger") else 0
                    msgs.append(f"{r['code']} ({kind}) crossed its long-cup trigger {lc['trigger']:.2f}; now {c} ({far:+.1f}%)."
                                + size(c) + (" Already over 3% above the trigger - check before buying." if far > 3 else ""))
        if r["type"] == "etf" and sy.get("state") == "live" and sy.get("system") == "Momentum" and not lc:
            k = f"mom:{r['code']}:{sy.get('date')}"
            if k not in sent:
                sent.add(k); msgs.append(f"{r['code']} (ETF) Momentum buy: entry {sy.get('entry'):.2f} on {sy.get('date')}, now {c}." + size(c))
    if prev is None:
        print(f"alerts: first run, recorded {len(sent)} existing signals without sending")
    elif msgs:
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import notify
            notify.send("Super (Member Direct) signals:\n" + "\n".join(msgs) + "\nGeneral information, not advice.")
        except Exception as ex:  # noqa: BLE001
            print("alert send failed", ex)
        print("alerts sent:", *msgs, sep="\n  ")
    return sorted(sent)


def app_systems(rows, ohlc, today):
    """1 Dec 2026 (Amritpal: "carefully check all and put them under a buy system as per app with position sizing"): every Member Direct
    code through the app's own Monthly ATH engine (tools/ath_scan.py analyse, ASX settings, the same prices as above - split-adjusted,
    not dividend-adjusted): base >= 24 months -> Momentum (exit: weekly close below the 30-week SMA); base 12-23 months -> Trend 9/21
    (exit: daily EMA 9 below EMA 21; stop EMA 21, at least 4% below). Entry: a daily close above the level, then the next session above
    that candle's high + 0.15% (CONFIRM). Liquidity floor A$0.2 m/day here (Member Direct ETFs are market-made; the ASX scan uses A$1 m).
    row["sys"] = the live trade (open / exit next open) or the waiting buy level; sizing happens on the phone (1% of the super account at
    risk to the stop, max 20% in one holding, A$1,500 minimum order)."""
    import sys as _s
    argv = _s.argv; _s.argv = [argv[0], "ASX"]
    try:
        import ath_scan as AS
    finally:
        _s.argv = argv
    AS.MINVAL = 2e5
    n_live = n_wait = 0
    for r in rows:
        x = ohlc.get(r["code"])
        if r.get("nodata") or x is None or len(x) < 300:
            continue
        X = pd.DataFrame({"Open": x.o, "High": x.h, "Low": x.l, "Close": x.c, "Volume": x.v.fillna(0)})
        try:
            ev, near, _ = AS.analyse(r["code"], X, today.date())
        except Exception as e:  # noqa: BLE001
            print("  app system", r["code"], e); continue
        live = [e for e in ev if e["status"] != "exited"]
        if live:
            e = live[-1]; mom = bool(e["main"])
            st = e["status"] if mom else e.get("tf_status", e["status"])
            if st == "exited":
                continue
            stop = (e.get("sma30") if mom else max(e.get("ema21") or 0, 0) or None)
            r["sys"] = dict(state="live", system="Momentum" if mom else "Trend 9/21", status=st, date=str(pd.Timestamp(e["date"]).date()),
                            entry=round(float(e["entry"]), 4), level=round(float(e["trigger"]), 4), base_m=int(e["base_months"]), kind=e["kind"],
                            stop=round(float(stop), 4) if stop else None, ret=round(float(e["ret"]) * 100, 1), peak=round(float(e["peak"]) * 100, 1),
                            exit_rule="weekly close below the 30-week average" if mom else "daily EMA 9 below EMA 21 (stop EMA 21)")
            n_live += 1
        elif near:
            mom = bool(near.get("main"))
            stop = near.get("sma30") if mom else (near.get("ema21") or None)
            r["sys"] = dict(state="wait", system="Momentum" if mom else "Trend 9/21", kind=near.get("kind"), buy_above=round(float(near["trigger"]), 4),
                            gap=round(float(near["gap_pct"]), 1), base_m=int(near.get("base_months") or 0), stop=round(float(stop), 4) if stop else None,
                            note={"confirm": "closed above the level: buy next session above this", "wait": "traded above the level: needs a daily close above it",
                                  "close": "needs a month close above the old high", "high": "buy when it trades above"}.get(near.get("kind"), ""))
            n_wait += 1
    print(f"  app systems: {n_live} live trades, {n_wait} waiting")


def main():
    U = pd.read_csv(os.path.join(ROOT, "data", "universe", "member_direct.csv"))
    codes = list(U.code); close = {}; high = {}; ohlc = {}
    for i in range(0, len(codes), 100):
        ch = [c + ".AX" for c in codes[i:i + 100]]
        d = yf.download(ch, start="2000-01-01", auto_adjust=False, progress=False, group_by="column", threads=True)   # split-adjusted, NOT dividend-adjusted: the highs TradingView shows (30 Nov: dividend adjusting lowered old highs and faked ATH breakouts)
        for t in ch:
            try:
                c = d["Close"][t].dropna(); h = d["High"][t].dropna()
            except Exception:  # noqa: BLE001
                continue
            if len(c) < 60:
                continue
            r = np.log(c).diff().abs(); bad = r[r > 0.35]
            if len(bad) and U.set_index("code").type.get(t[:-3]) != "share":      # ETF data glitch: keep the clean part
                c = c[c.index > bad.index[-1]]; h = h[h.index > bad.index[-1]]
            close[t[:-3]] = c; high[t[:-3]] = h
            try:
                ohlc[t[:-3]] = pd.DataFrame({"o": d["Open"][t], "h": d["High"][t], "l": d["Low"][t], "c": d["Close"][t], "v": d["Volume"][t]}).dropna(subset=["c"]).loc[c.index[0]:]
            except Exception:  # noqa: BLE001
                pass
    gp = {}; tl = set()
    try:
        G = json.load(open(os.path.join(ROOT, "data", "scan", "asx", "group_pulse.json")))
        gp = {k: (v[0], v[1]) for k, v in (G.get("stock") or {}).items()}
    except Exception:  # noqa: BLE001
        pass
    try:
        T = json.load(open(os.path.join(ROOT, "data", "scan", "asx", "trend_scan.json")))
        tl = {r["symbol"] for r in T.get("rows", []) if r.get("list") == "trend"}
    except Exception:  # noqa: BLE001
        pass
    today = pd.Timestamp(datetime.now(timezone.utc).date())
    rows = []
    for _, u in U.iterrows():
        c = close.get(u.code)
        if c is None or len(c) < 30:
            rows.append(dict(code=u.code, type=u.type, name=u["name"], nodata=True)); continue
        h = high[u.code]
        m_end = c.index[-1].to_period("M")
        done = c[c.index.to_period("M") < m_end]                          # completed months only
        M = done.resample("ME").last(); MH = h[h.index <= done.index[-1]].resample("ME").max() if len(done) else pd.Series(dtype=float)
        mclose = False; base = None
        if len(M) >= 13:
            prev_hi = MH.iloc[:-1]; ath_i = int(np.argmax(prev_hi.to_numpy())); base = len(prev_hi) - ath_i
            mclose = bool(M.iloc[-1] > prev_hi.max() and base >= 12)
        # long cup (30 Nov 2026, super_ath_etf.py: 6 trades since 2008, 5 won, +14% each after tax): a completed month closes above the
        # all-time high (highest high of earlier months) after a base of 36+ months with a cup 30%+ deep; buy-stop = that month's high
        # + 0.15% for the next 3 months while above a rising 30-week SMA; exit after a weekly close below the 30-week SMA.
        lc = None
        mlow = c[c.index <= (done.index[-1] if len(done) else c.index[0])].resample("ME").min() if len(done) else pd.Series(dtype=float)
        for back in (1, 2, 3):
            k = len(M) - back
            if k < 37 or len(MH) <= k:
                continue
            prev = MH.iloc[:k]; a = int(np.argmax(prev.to_numpy())); b = k - a
            if M.iloc[k] > prev.max() and b >= 36:
                dep = float(mlow.iloc[a + 1:k].min() / prev.max() - 1) if k > a + 1 else 0.0
                if dep <= -0.30:
                    trig = float(MH.iloc[k]) * 1.0015
                    lc = dict(month=str(M.index[k])[:7], base_m=b, depth=round(dep * 100), trigger=round(trig, 4),
                              hit=bool((h[h.index > M.index[k]] >= trig).any()), age=back)
                    break
        lc_near = None
        if len(MH) > 37:
            a = int(np.argmax(MH.to_numpy())); b = len(MH) - a; dep = float(mlow.iloc[a + 1:].min() / MH.max() - 1) if a + 1 < len(mlow) else 0.0
            if b >= 36 and dep <= -0.30 and c.iloc[-1] >= 0.90 * MH.max():
                lc_near = dict(ath=round(float(MH.max()), 4), base_m=b, depth=round(dep * 100), gap=round((MH.max() / c.iloc[-1] - 1) * 100, 1))
        W = c.resample("W-FRI").last()
        if c.index[-1].weekday() != 4:
            W = W.iloc[:-1]
        s30 = W.rolling(30).mean()
        up30 = bool(len(W) > 35 and W.iloc[-1] > s30.iloc[-1] and s30.iloc[-1] > s30.iloc[-5])
        if lc and lc["hit"] and not up30:
            lc = None                                                     # the trade has already exited (weekly close below the 30-week SMA)
        e9 = c.ewm(span=9, adjust=False).mean().iloc[-1]; e21 = c.ewm(span=21, adjust=False).mean().iloc[-1]
        ath = float(h.max()); near = bool(c.iloc[-1] >= 0.95 * ath)
        r6 = float(c.iloc[-1] / c.iloc[-127] - 1) * 100 if len(c) > 127 else None
        g = gp.get(u.code) if u.type != "etf" else None
        rows.append(dict(code=u.code, type=u.type, name=u["name"], close=round(float(c.iloc[-1]), 4), date=str(c.index[-1].date()),
                         mclose=mclose, base_m=base, near=near, off_ath=round((c.iloc[-1] / ath - 1) * 100, 1), up30=up30,
                         sma30w=round(float(s30.iloc[-1]), 4) if len(W) > 30 else None, e921=bool(e9 > e21), r6=None if r6 is None else round(r6, 1),
                         group=g[0] if g else None, pulse=round(g[1]) if g else None, t921=u.code in tl, longcup=lc, longcup_near=lc_near))
    app_systems(rows, ohlc, today)
    ok = [r for r in rows if r.get("r6") is not None]
    rk = pd.Series({r["code"]: r["r6"] for r in ok}).rank(pct=True) * 100
    for r in rows:
        if r.get("nodata"):
            continue
        r["rs_rank"] = round(float(rk.get(r["code"], np.nan)), 0) if r["code"] in rk else None
        r["score"] = 5 * bool((r.get("sys") or {}).get("state") == "live") + 2 * bool(r.get("sys")) + 4 * bool(r.get("longcup")) + 3 * r["mclose"] + r["near"] + 2 * r["up30"] + r["e921"] + (1 if (r.get("pulse") or 0) >= 60 else 0)
    rows.sort(key=lambda r: (-(r.get("score") or -1), -(r.get("r6") or -999)))
    # charts for the shortlist (30 Nov 2026, "have you include all member direct shortlisted charts also"): top 40 ETFs, top 30 shares /
    # LICs, the basket ETFs and every long cup / forming / month-close one. Daily (last 260 sessions) and weekly (last 260 weeks) OHLC.
    cdir = os.path.join(ROOT, "data", "scan", "super_charts"); os.makedirs(cdir, exist_ok=True)
    for f in os.listdir(cdir):
        os.remove(os.path.join(cdir, f))
    live = [r for r in rows if not r.get("nodata")]
    want = [r["code"] for r in live if r["type"] == "etf"][:40] + [r["code"] for r in live if r["type"] != "etf"][:30]
    want += [k for b in BASKETS.values() for k in b["w"] if k != "CASH"]
    want += [r["code"] for r in live if r.get("longcup") or r.get("longcup_near") or r.get("mclose")]
    want += [r["code"] for r in live if r.get("sys")]
    for code in dict.fromkeys(want):
        x = ohlc.get(code)
        if x is None or not len(x):
            continue
        r = next(z for z in rows if z["code"] == code)
        bm = (r.get("longcup") or r.get("longcup_near") or {}).get("base_m") or r.get("base_m") or 0
        nw = max(260, int(bm * 4.35) + 40)                              # show the whole cup: back to its left lip and a bit before
        dd = x.iloc[-260:]; w = x.resample("W-FRI").agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()
        w30 = w.c.rolling(30).mean(); w = w.iloc[-nw:]; w30 = w30.iloc[-nw:]
        dp = 4 if float(x.c.iloc[-1]) < 2 else 3
        rd = lambda v: [round(float(z), dp) for z in v]
        json.dump(dict(code=code, d=dict(t=[str(t.date()) for t in dd.index], o=rd(dd.o), h=rd(dd.h), l=rd(dd.l), c=rd(dd.c)),
                       w=dict(t=[str(t.date()) for t in w.index], o=rd(w.o), h=rd(w.h), l=rd(w.l), c=rd(w.c),
                              s30=[None if np.isnan(z) else round(float(z), dp) for z in w30]),
                       ath=round(float(high[code].max()), dp), trigger=(r.get("longcup") or {}).get("trigger")),
                  open(os.path.join(cdir, f"{code}.json"), "w"), separators=(",", ":"))
        r["chart"] = True
    px = {k: next((r["close"] for r in rows if r["code"] == k and not r.get("nodata")), None) for b in BASKETS.values() for k in b["w"]}
    out = dict(generated=datetime.now(timezone.utc).isoformat(timespec="seconds"), asof=max(r.get("date", "") for r in rows),
               n=len(rows), rows=rows, baskets=BASKETS, prices=px, cash_rate=5.60,
               note="Member Direct list as sent on 30 Nov 2026. Shortlist = watch only: ASX systems didn't beat the ASX 200 and strength picks "
                    "in super trailed the fixed basket (tools/research/super_sip.py, super_basket.py, super_compare.py).")
    out["alerted"] = alerts(rows)
    json.dump(out, open(OUT, "w"), separators=(",", ":"))
    for r in rows:
        if r.get("longcup") or r.get("longcup_near"):
            print(f"  {r['code']} {r['type']}: long cup {r.get('longcup')} near {r.get('longcup_near')}")
    print(f"super_md: {len(rows)} codes, {sum(1 for r in rows if r.get('nodata'))} without data, "
          f"{sum(1 for r in rows if r.get('mclose'))} month-close ATH, {sum(1 for r in rows if r.get('up30'))} above a rising 30-week SMA")


if __name__ == "__main__":
    main()
