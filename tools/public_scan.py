"""Public scanner data (12 Dec 2026, Amritpal: "Start building a version of app ... a world class scanner app to start with" ->
textbook scans only (his own systems stay private), India NSE + US + ASX + crypto, minimum effort).

Nightly, per market: daily bars from Yahoo (NSE sessions checked against NSE's bhavcopy), liquid names only, then well-known
textbook scans - nothing from the private systems:
  new 52-week high, near 52-week high, new all-time high (data from 2015), Minervini trend template (8 rules), cup-with-handle
  style breakout (O'Neil: base 7-65 weeks, 12-35% deep, first close above the left rim's high), tight range (10-day range <= 6% above a
  rising 50-day), pullback to a rising 50-day, golden cross / death cross (last 5 sessions), volume surge (>= 3x the 50-day
  average volume, up >= 3%), gap up >= 4%, RSI(14) under 30 above the 200-day (dip in an uptrend), RSI(14) over 70, RS leaders
  (IBD-style RS rating >= 90), top gainers / losers (day and week).
Plus breadth (% above the 50/200-day, new highs vs lows, up vs down) and an RS rating 1-99 for every name.
Output (orphan branch public-data, force-pushed nightly so the repo doesn't grow):
  public/<mk>.json        rows for every liquid name + scan membership + breadth
  public/charts/<mk>/<sym>.json   last 260 daily bars of every name in any scan
PILOT env: 150 names per market. MARKETS env: comma list (default NSE,US,ASX,CRYPTO)."""
import json
import os
import sys
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import nse_bhav; nse_bhav.install()  # noqa: E402,E702  recent NSE sessions from NSE's bhavcopy
from global_universe import MARKETS, symbols  # noqa: E402

PILOT = bool(os.environ.get("PILOT"))
OUT = os.environ.get("OUT", "public")
CRYPTO = ["BTC", "ETH", "SOL", "XRP", "BNB", "ADA", "DOGE", "TRX", "AVAX", "LINK", "DOT", "LTC", "BCH", "XLM", "HBAR", "TON11419",
          "SUI20947", "SHIB", "UNI7083", "NEAR", "APT21794", "ICP", "ETC", "AAVE", "ATOM", "FIL", "ARB11841", "OP", "INJ", "RENDER",
          "ALGO", "VET", "MKR", "SEI", "TIA22861", "STX4847", "IMX10603", "GRT6719", "PEPE24478", "WIF", "BONK", "FET", "TAO22974",
          "ONDO", "JUP29210", "KAS", "XMR", "HYPE32196", "ENA", "PENDLE"]
CFG = {**MARKETS, "CRYPTO": dict(label="Crypto", currency="$", min_value=5e6, value_unit=1e6, value_label="$ m", benchmark="BTC-USD",
                                 benchmark_name="Bitcoin")}
MIN_PX = {"NSE": 20, "US": 3, "ASX": 0.2, "CRYPTO": 0}
SCANS = [
    ("high52", "New 52-week high", "Closed at the highest level of the past year."),
    ("near52", "Near 52-week high", "Within 3% of the 52-week high close."),
    ("ath", "New all-time high", "Highest close in the data (from 2015)."),
    ("template", "Trend template", "All 8 of Minervini's trend-template rules pass."),
    ("cup", "Cup breakout", "First close above the left rim of a 7-65 week base that was 12-35% deep."),
    ("tight", "Tight range", "Last 10 sessions within 6%, above a rising 50-day average."),
    ("pull50", "Pullback to 50-day", "Low touched a rising 50-day average, close held above it."),
    ("golden", "Golden cross", "50-day average crossed above the 200-day in the last 5 sessions."),
    ("death", "Death cross", "50-day average crossed below the 200-day in the last 5 sessions."),
    ("volsurge", "Volume surge", "Volume 3x the 50-day average on a 3%+ up day."),
    ("gapup", "Gap up", "Opened 4%+ above the previous high and held."),
    ("dip", "RSI dip in uptrend", "RSI(14) under 30 while above the 200-day average."),
    ("overbought", "RSI over 70", "RSI(14) above 70."),
    ("rsleaders", "RS leaders", "Relative-strength rating 90 or more."),
    ("gainers", "Top gainers today", "Biggest one-day rises."),
    ("losers", "Top losers today", "Biggest one-day falls."),
    ("week", "Best this week", "Biggest 5-session rises."),
]


def rsi(c, n=14):
    d = np.diff(c, prepend=c[0]); up = pd.Series(np.clip(d, 0, None)).ewm(alpha=1 / n, adjust=False).mean().to_numpy()
    dn = pd.Series(np.clip(-d, 0, None)).ewm(alpha=1 / n, adjust=False).mean().to_numpy()
    return 100 - 100 / (1 + up / np.where(dn == 0, 1e-12, dn))


def feats(sym, x):
    o, h, l, c, v = (x[k].to_numpy(float) for k in ("Open", "High", "Low", "Close", "Volume")); n = len(c)
    if n < 60:
        return None
    s = lambda w: pd.Series(c).rolling(w).mean().to_numpy()  # noqa: E731
    m50, m150, m200 = s(50), s(150), s(200)
    v50 = pd.Series(v).rolling(50).mean().to_numpy(); r = rsi(c)
    i = n - 1; ret = lambda k: (c[i] / c[i - k] - 1) if i >= k and c[i - k] > 0 else np.nan  # noqa: E731
    hi52 = c[max(0, i - 251):i].max() if i > 1 else np.nan; lo52 = c[max(0, i - 251):i + 1].min()
    hi52h = h[max(0, i - 251):i + 1].max()
    f = dict(s=sym, c=round(float(c[i]), 4), ch=round(ret(1) * 100, 2) if i else None, w=round(ret(5) * 100, 2) if i >= 5 else None,
             m=round(ret(21) * 100, 2) if i >= 21 else None, y=round(ret(252) * 100, 1) if i >= 252 else None,
             rsi=round(float(r[i]), 1), off=round((c[i] / hi52h - 1) * 100, 1),
             val=float(np.nanmean((c * v)[-20:])), d=str(x.index[-1].date()))
    rs_raw = np.nansum([0.4 * ret(63), 0.2 * ret(126), 0.2 * ret(189), 0.2 * ret(252)]) if i >= 252 else (ret(63) if i >= 63 else np.nan)
    f["_rs"] = rs_raw; f["a50"] = bool(np.isfinite(m50[i]) and c[i] > m50[i]); f["a200"] = bool(np.isfinite(m200[i]) and c[i] > m200[i])
    tags = []
    if i >= 252 and c[i] > hi52:
        tags.append("high52")
    elif i >= 252 and c[i] >= hi52 * 0.97:
        tags.append("near52")
    if i >= 500 and c[i] > c[:i].max():
        tags.append("ath")
    if i >= 252 and np.isfinite(m200[i - 21]):
        tt = [c[i] > m150[i] and c[i] > m200[i], m150[i] > m200[i], m200[i] > m200[i - 21], m50[i] > m150[i] and m50[i] > m200[i],
              c[i] > m50[i], c[i] >= 1.3 * lo52, c[i] >= 0.75 * c[i - 251:i + 1].max()]
        f["_tt"] = all(tt)
    # cup: left rim = highest high 35-325 sessions back, first close above it today, depth 12-35%, nothing higher since the rim
    if i >= 60:
        lo_, hi_ = max(0, i - 325), i - 35
        if hi_ > lo_:
            a = lo_ + int(np.argmax(h[lo_:hi_])); rim = h[a]
            if c[a + 1:i].max() <= rim and c[i] > rim and c[i - 1] <= rim:      # no CLOSE above the rim since (intraday pokes allowed)
                dep = 1 - l[a:i].min() / rim
                if 0.12 <= dep <= 0.35:
                    tags.append("cup"); f["cup"] = dict(rim=round(float(rim), 4), depth=round(dep * 100, 1), weeks=round((i - a) / 5))
    up50 = np.isfinite(m50[i - 10]) and m50[i] > m50[i - 10]
    if i >= 60 and up50 and c[i] > m50[i] and h[i - 9:i + 1].max() / l[i - 9:i + 1].min() - 1 <= 0.06:
        tags.append("tight")
    if i >= 60 and up50 and l[i] <= m50[i] * 1.01 and c[i] > m50[i] and c[i - 5] > m50[i - 5] * 1.03:
        tags.append("pull50")
    if i >= 205:
        x50 = m50[i - 5:i + 1] > m200[i - 5:i + 1]
        if x50[-1] and not x50[0]:
            tags.append("golden")
        if x50[0] and not x50[-1]:
            tags.append("death")
    if i >= 50 and np.isfinite(v50[i - 1]) and v50[i - 1] > 0 and v[i] >= 3 * v50[i - 1] and ret(1) >= 0.03:
        tags.append("volsurge"); f["vx"] = round(float(v[i] / v50[i - 1]), 1)
    if i >= 1 and o[i] >= h[i - 1] * 1.04 and c[i] >= o[i]:
        tags.append("gapup")
    if r[i] < 30 and f["a200"]:
        tags.append("dip")
    if r[i] > 70:
        tags.append("overbought")
    f["t"] = tags
    bars = x.iloc[-260:]
    chart = dict(d=[str(t.date()) for t in bars.index], o=bars.Open.round(4).tolist(), h=bars.High.round(4).tolist(),
                 l=bars.Low.round(4).tolist(), c=bars.Close.round(4).tolist(), v=bars.Volume.astype(float).round(0).tolist())
    return f, chart


def universe(mk):
    if mk == "CRYPTO":
        names = {"TON11419": "Toncoin", "SUI20947": "Sui", "UNI7083": "Uniswap", "APT21794": "Aptos", "ARB11841": "Arbitrum",
                 "TIA22861": "Celestia", "STX4847": "Stacks", "IMX10603": "Immutable", "GRT6719": "The Graph", "PEPE24478": "Pepe",
                 "TAO22974": "Bittensor", "JUP29210": "Jupiter", "HYPE32196": "Hyperliquid"}
        return pd.DataFrame({"symbol": [s if s not in names else ''.join(ch for ch in s if ch.isalpha()) for s in CRYPTO],
                             "ticker": [s + "-USD" for s in CRYPTO], "name": [names.get(s, s) for s in CRYPTO], "board": "crypto"})
    return symbols(mk)


def run(mk):
    cf = CFG[mk]; u = universe(mk)
    if PILOT:
        u = u.sort_values("symbol").head(150)
    name = dict(zip(u.ticker, u.name)); disp = dict(zip(u.ticker, u.symbol))
    ind = {}
    if mk == "NSE" and os.path.exists("data/universe/nse_industry.csv"):
        t = pd.read_csv("data/universe/nse_industry.csv"); ind = dict(zip(t.symbol.astype(str), t.sector.fillna("").astype(str)))
    rows, charts = [], {}; tick = list(u.ticker)
    for k in range(0, len(tick), 200):
        ch = tick[k:k + 200]; D = None
        for _ in range(3):
            try:
                D = yf.download(ch, start="2015-01-01", auto_adjust=True, progress=False, group_by="column", threads=True); break
            except Exception as e:  # noqa: BLE001
                print("retry", e, flush=True); time.sleep(15)
        if D is None or D.empty:
            continue
        for t in ch:
            try:
                x = pd.DataFrame({q: D[q][t] for q in ("Open", "High", "Low", "Close", "Volume")}).dropna(subset=["Close"])
            except Exception:  # noqa: BLE001
                continue
            x = x[(x.Close > 0)].copy(); x["Volume"] = x.Volume.fillna(0)
            if len(x) < 60 or x.index[-1] < pd.Timestamp.now() - pd.Timedelta(days=10):
                continue
            x.index = pd.to_datetime(x.index).tz_localize(None)
            r = feats(disp[t], x)
            if r is None:
                continue
            f, chart = r
            if f["val"] < cf["min_value"] or f["c"] < MIN_PX.get(mk, 0):
                continue
            f["n"] = str(name.get(t, ""))[:60]; f["val"] = round(f["val"] / cf["value_unit"], 2)
            if ind.get(f["s"]):
                f["sec"] = ind[f["s"]]
            rows.append(f); charts[f["s"]] = chart
        print(f"{mk}: {k + len(ch)}/{len(tick)} downloaded, {len(rows)} liquid", flush=True); time.sleep(1)
    if not rows:
        return None
    R = pd.DataFrame(rows)
    R["rs"] = (R["_rs"].rank(pct=True) * 98 + 1).round().fillna(1).astype(int)
    last = R.d.max(); R = R[R.d >= (pd.Timestamp(last) - pd.Timedelta(days=4)).strftime("%Y-%m-%d")]
    for i, r in R.iterrows():
        t = list(r.t)
        if r.get("_tt") is True and r.rs >= 70:
            t.append("template")
        if r.rs >= 90:
            t.append("rsleaders")
        R.at[i, "t"] = t
    nt = max(5, min(30, len(R) // 5))
    top = lambda col, asc, n=nt: set(R.dropna(subset=[col]).sort_values(col, ascending=asc).head(n).s)  # noqa: E731
    g, lz, wk = top("ch", False), top("ch", True), top("w", False)
    R["t"] = [list(t) + (["gainers"] if s in g else []) + (["losers"] if s in lz else []) + (["week"] if s in wk else []) for s, t in zip(R.s, R.t)]
    br = dict(n=int(len(R)), above50=round(R.a50.mean() * 100, 1), above200=round(R.a200.mean() * 100, 1),
              highs=int(R.t.map(lambda t: "high52" in t).sum()), lows=int((R.off <= -50).sum()), up=int((R.ch > 0).sum()), down=int((R.ch < 0).sum()))
    keep = ["s", "n", "c", "ch", "w", "m", "y", "rsi", "off", "rs", "val", "t"] + [c for c in ("sec", "cup", "vx") if c in R.columns]
    out_rows = []
    for r in R[keep].to_dict("records"):
        r = {k: v for k, v in r.items() if not (isinstance(v, float) and np.isnan(v))}
        out_rows.append(r)
    counts = {k: int(R.t.map(lambda t, k=k: k in t).sum()) for k, *_ in SCANS}
    doc = dict(market=mk, label=cf["label"], currency=cf["currency"], value_label=cf["value_label"], asof=last,
               generated=datetime.now(timezone.utc).isoformat(timespec="seconds"), breadth=br, counts=counts,
               scans=[dict(id=k, name=n_, how=h_) for k, n_, h_ in SCANS], rows=out_rows)
    os.makedirs(f"{OUT}/charts/{mk}", exist_ok=True)
    hit = {r["s"] for r in out_rows if r["t"]}
    for s in hit:
        json.dump(charts[s], open(f"{OUT}/charts/{mk}/{s}.json", "w"), separators=(",", ":"))
    json.dump(doc, open(f"{OUT}/{mk}.json", "w"), separators=(",", ":"), default=str)
    print(f"R| {mk}: {len(out_rows)} names, as of {last}, {len(hit)} in scans | " + ", ".join(f"{k} {v}" for k, v in counts.items()), flush=True)
    return dict(market=mk, label=cf["label"], asof=last, n=len(out_rows))


def main():
    os.makedirs(OUT, exist_ok=True); idx = []
    for mk in os.environ.get("MARKETS", "NSE,US,ASX,CRYPTO").split(","):
        try:
            r = run(mk.strip())
            if r:
                idx.append(r)
        except Exception as e:  # noqa: BLE001
            print("R| market failed", mk, e, flush=True)
    json.dump(dict(generated=datetime.now(timezone.utc).isoformat(timespec="seconds"), markets=idx), open(f"{OUT}/index.json", "w"))


if __name__ == "__main__":
    main()
