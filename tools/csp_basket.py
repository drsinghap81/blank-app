"""Cash-secured put basket at the next support (2 Dec 2026, Amritpal: "Create a basket of cash secured put in app with right put strikes").
Rules as tested (claude/covered-call-adjustments-wheel-martingale-test.md, claude/put-at-support-stock-ranking.md; NSE 2011-26 with the full
strike value in a liquid fund ~9%/yr, worst fall -16% on 12 large caps, no losing year):
  support  = the nearest daily swing low (lowest low of 10 sessions each side, last 250 sessions) 3-15% under the close; none -> 10% under
  strike   = the highest listed put strike at or under the support, this month's expiry (next month when 4 or fewer sessions are left)
  roll     = when a daily CLOSE is under the strike with 2+ sessions left: buy the put back, sell next month's put at the new support
  expiry   = an in-the-money put is bought back / settled at its value (no delivery) and the next month's put sold at the new support
  cash     = keep strike x lot size aside (a liquid fund pledged for margin)
Each evening after the NSE close: Yahoo daily prices (supports, 200-day average) + the day's NSE F&O bhavcopy (put prices, lot sizes,
expiries) -> data/scan/csp_basket.json (rows + a paper book of 1 lot each, started on the first run). Paper only - nothing is ordered."""
import io
import json
import os
import time
import zipfile
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests
import yfinance as yf

NAMES = ["BHARTIARTL", "SBIN", "TATASTEEL", "COALINDIA", "ITC", "HINDALCO", "SUNPHARMA", "DRREDDY", "M&M", "EICHERMOT"]
ALT = ["ICICIBANK", "TCS"]
OUT = "data/scan/csp_basket.json"
SLIP = 0.01


def ist_today():
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def bhav(d):
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
                      "Referer": "https://www.nseindia.com/"})
    for _ in range(3):
        try:
            r = s.get(f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip", timeout=40)
            if r.status_code == 200 and r.content[:2] == b"PK":
                z = zipfile.ZipFile(io.BytesIO(r.content)); return pd.read_csv(z.open(z.namelist()[0]))
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)
    return None


def sessions(a, b):
    return int(np.busday_count(a, b))                 # weekdays after a up to (not incl.) b; NSE holidays ignored


def support(x, c):
    lo = x.Low.iloc[-250:].values; idx = x.index[-250:]; best = None
    for i in range(10, len(lo) - 10):
        if lo[i] == lo[i - 10:i + 11].min() and c * 0.85 <= lo[i] <= c * 0.97:
            if best is None or lo[i] > best[0]:
                best = (float(lo[i]), idx[i].date().isoformat())
    return best


def wk_support(x, c):
    w = x.resample("W-FRI").agg({"Low": "min"}).dropna().iloc[-156:]; v = w.Low.values; out = []
    for i in range(4, len(v) - 4):
        if v[i] == v[i - 4:i + 5].min() and v[i] < c:
            out.append(float(v[i]))
    return round(max(out), 2) if out else None


def main():
    today = ist_today()
    old = {}
    try:
        old = json.load(open(OUT))
    except Exception:  # noqa: BLE001
        pass
    B = None; bd = today
    for k in range(6):                                 # the latest bhavcopy (today after ~18:30 IST, else the day before)
        bd = today - timedelta(days=k)
        if bd.weekday() < 5:
            B = bhav(bd)
            if B is not None:
                break
    if B is None:
        print("no bhavcopy"); return
    B = B[B.FinInstrmTp.isin(["STO"]) & (B.OptnTp == "PE")].copy()
    B["exp"] = pd.to_datetime(B.XpryDt).dt.date
    B["px"] = np.where(B.TtlTradgVol.fillna(0) > 0, B.ClsPric, B.SttlmPric)
    syms = NAMES + ALT
    X = yf.download([s + ".NS" for s in syms], period="3y", auto_adjust=False, progress=False, group_by="ticker")
    asof = bd.isoformat()

    def chain(sym):
        return B[B.TckrSymb == sym]

    def pick(sym, c, x, after=None):
        """the strike / expiry the rule sells now"""
        ch = chain(sym)
        exps = sorted(e for e in ch.exp.unique() if e >= bd and (after is None or e > after))
        exps = [e for e in exps if sessions(bd, e) > 4] or exps[1:2] or exps
        if not exps:
            return None
        e = exps[0]; sp = support(x, c); lvl = sp[0] if sp else c * 0.90
        g = ch[(ch.exp == e) & (ch.StrkPric <= lvl)].sort_values("StrkPric")
        if g.empty:
            return None
        r = g.iloc[-1]
        return dict(expiry=e.isoformat(), strike=float(r.StrkPric), premium=float(r.px), lot=int(r.get("NewBrdLotQty") or 0),
                    oi=int(r.OpnIntrst or 0), vol=int(r.TtlTradgVol or 0), support=round(lvl, 2), support_date=sp[1] if sp else None,
                    support_kind="daily swing low" if sp else "none 3-15% under: 10% under the price", left=sessions(bd, e))

    def put_px(sym, e, k):
        g = chain(sym); g = g[(g.exp.astype(str) == e) & (g.StrkPric == k)]
        return float(g.px.iloc[0]) if len(g) else None

    rows = []
    for sym in syms:
        try:
            x = X[sym + ".NS"].dropna()
        except Exception:  # noqa: BLE001
            continue
        if len(x) < 260:
            continue
        c = float(x.Close.iloc[-1]); s200 = float(x.Close.rolling(200).mean().iloc[-1])
        p = pick(sym, c, x)
        if not p:
            continue
        rows.append(dict(symbol=sym, alt=sym in ALT, close=round(c, 2), sma200=round(s200, 2), uptrend=c > s200, wk_support=wk_support(x, c),
                         dist=round((p["strike"] / c - 1) * 100, 1), prem_pct=round(p["premium"] / p["strike"] * 100, 2),
                         cash_lot=round(p["strike"] * p["lot"]), prem_lot=round(p["premium"] * p["lot"]), **p))
        rows[-1]["_x"] = x
    # ---- paper book: 1 lot each of the 10, rolled by the rules
    book = old.get("book") or dict(start=asof, pos={}, closed=[], cash_pnl=0.0)
    R = {r["symbol"]: r for r in rows}
    for sym in NAMES:
        r = R.get(sym)
        if not r:
            continue
        ps = book["pos"].get(sym)
        if ps and ps.get("day") == asof:
            continue
        if ps:
            e = ps["expiry"]; left = sessions(bd, date.fromisoformat(e))
            cur = put_px(sym, e, ps["strike"])
            if date.fromisoformat(e) <= bd or cur is None and date.fromisoformat(e) < bd:     # expiry passed: settle at intrinsic
                intr = max(0.0, ps["strike"] - r["close"])
                pnl = (ps["premium"] * (1 - SLIP) - intr * (1 + SLIP if intr else 0)) * ps["lot"]
                book["closed"].append(dict(symbol=sym, sold=ps["day"], strike=ps["strike"], expiry=e, premium=ps["premium"], out=round(intr, 2),
                                           why="expired" + (" in the money" if intr else " worthless"), pnl=round(pnl), lot=ps["lot"]))
                book["cash_pnl"] += pnl; ps = None
            elif r["close"] < ps["strike"] and left >= 2 and cur is not None:                  # a close under the strike: roll down
                pnl = (ps["premium"] * (1 - SLIP) - cur * (1 + SLIP)) * ps["lot"]
                book["closed"].append(dict(symbol=sym, sold=ps["day"], strike=ps["strike"], expiry=e, premium=ps["premium"], out=round(cur, 2),
                                           why=f"rolled: closed {r['close']} under the strike", pnl=round(pnl), lot=ps["lot"], day=asof))
                book["cash_pnl"] += pnl; ps = None
                nx = pick(sym, r["close"], r["_x"], after=date.fromisoformat(e))
                if nx:
                    book["pos"][sym] = dict(day=asof, **{k: nx[k] for k in ("expiry", "strike", "premium", "lot", "support")})
                    continue
            else:
                ps["now"] = cur; ps["left"] = left
                book["pos"][sym] = ps; continue
        book["pos"].pop(sym, None)
        book["pos"][sym] = dict(day=asof, **{k: r[k] for k in ("expiry", "strike", "premium", "lot", "support")})
    mtm = sum(((p["premium"] - (p.get("now") if p.get("now") is not None else p["premium"])) * p["lot"]) for p in book["pos"].values())
    coll = sum(p["strike"] * p["lot"] for p in book["pos"].values())
    book.update(asof=asof, open_pnl=round(mtm), collateral=round(coll), total_pnl=round(book["cash_pnl"] + mtm),
                ret_pct=round((book["cash_pnl"] + mtm) / coll * 100, 2) if coll else None)
    book["closed"] = book["closed"][-200:]
    for r in rows:
        r.pop("_x", None)
        ps = book["pos"].get(r["symbol"])
        if ps:
            r["held"] = dict(strike=ps["strike"], expiry=ps["expiry"], premium=ps["premium"], now=ps.get("now"), since=ps["day"],
                             roll=r["close"] < ps["strike"])
    out = dict(generated=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), asof=asof, rules=__doc__.split("Each evening")[0].strip(),
               test="NSE 2011-26, 12 large caps, full strike value in a liquid fund at 6.5%: ~9%/yr, worst fall -16% (Covid 2020), no losing year; "
                    "puts added ~2.5-3 points a year over the fund.", rows=rows, book=book)
    json.dump(out, open(OUT, "w"), indent=1, default=str)
    print(f"{asof}: {len(rows)} rows; paper {len(book['pos'])} puts, collateral {coll:,.0f}, P&L {book['total_pnl']:,}")


if __name__ == "__main__":
    main()
