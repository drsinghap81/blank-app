"""13 Dec 2026 (Amritpal attached three intraday strategies with claimed win rates):
  S1  15-minute RSI + VWAP pullback (claim 55-65% won): long at the next open when the close is above session VWAP, the previous RSI(14)
      closed < 30 and this one >= 30. Stop = signal close - 1.5 ATR(14). Out when RSI closes >= 65 (next open), price touches the
      session high made before the entry, or 15 minutes before the close.
      (The attached Pine script tests `high >= sessionHigh` with sessionHigh already including this bar's high, so it exits every trade
      one bar after entry - a bug; the text rule is used here.)
  S2  5-minute VWAP +-2 SD fade (claim 60-70%): 10:30-15:00 exchange time; the previous bar's high pierced the +2 SD band, this bar
      closes back inside it on volume < 80% of the 20-bar average -> short next open (long mirror at -2 SD). Stop = 5-bar swing
      high + 1 ATR(14). Target = session VWAP; time stop 15 minutes before the close.
  S3  5-minute 15-minute ORB, 1:1 (claim 54-56%): buy-stop above / sell-stop below the first 15 minutes' range, first one wins,
      one trade a day; stop at the range midpoint, target 1x the risk; out at the close.
Markets / data:
  crypto  BTCUSDT, ETHUSDT 5m Binance 2020 -> now (session = UTC day; S2 window 10:30-15:00 UTC); costs 0.10% a round trip
  nse     Nifty 100 stocks, Yahoo 5m, last 60 days (09:15-15:30 IST); costs 0.06%
  us      30 liquid US stocks / ETFs, Yahoo 5m, last 60 days (09:30-16:00 ET); costs 0.02%
Result per trade: win %, R (gross and after costs), % of price; one position per symbol at a time; a bar hitting stop and target
counts as stopped."""
import io, os, sys, urllib.request, zipfile
from datetime import date, timedelta, time as dtime
import numpy as np, pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); U = os.path.join(HERE, "..", "..", "data", "universe")
PILOT = os.environ.get("PILOT") == "1"
US = ["SPY", "QQQ", "IWM", "DIA", "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA", "AMD", "AVGO", "NFLX", "JPM", "BAC", "XOM",
      "UNH", "V", "MA", "COST", "WMT", "LLY", "ORCL", "CRM", "ADBE", "INTC", "PLTR", "SMCI", "COIN"]


def binance(sym, tf="5m", start=date(2020, 1, 1)):
    frames = []; today = date.today(); d = start; urls = []
    while d < today.replace(day=1):
        urls.append(f"https://data.binance.vision/data/spot/monthly/klines/{sym}/{tf}/{sym}-{tf}-{d:%Y-%m}.zip")
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    d = today.replace(day=1)
    while d < today:
        urls.append(f"https://data.binance.vision/data/spot/daily/klines/{sym}/{tf}/{sym}-{tf}-{d:%Y-%m-%d}.zip"); d += timedelta(days=1)
    for u in urls:
        try:
            z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(u, timeout=60).read()))
            frames.append(pd.read_csv(z.open(z.namelist()[0]), header=None, usecols=[0, 1, 2, 3, 4, 5]))
        except Exception:  # noqa: BLE001
            pass
    x = pd.concat(frames); x.columns = ["t", "Open", "High", "Low", "Close", "Volume"]
    t = x.t.astype("int64"); t = np.where(t > 1e14, t // 1000, t)
    x.index = pd.to_datetime(t, unit="ms"); x = x.drop(columns="t").astype(float)
    return x[~x.index.duplicated()].sort_index()


def yahoo(tickers, tz):
    import yfinance as yf
    D = {}
    for k in range(0, len(tickers), 25):
        chunk = tickers[k:k + 25]
        x = yf.download(chunk, period="60d", interval="5m", group_by="ticker", progress=False, auto_adjust=False, threads=True, prepost=False)
        for t in chunk:
            try:
                y = x[t][["Open", "High", "Low", "Close", "Volume"]].dropna()
            except Exception:  # noqa: BLE001
                continue
            if len(y) > 500:
                y.index = pd.to_datetime(y.index).tz_convert(tz).tz_localize(None); D[t.replace(".NS", "")] = y.astype(float)
    return D


def nse_univ():
    out = []
    for f in ("nifty50.csv", "niftynext50.csv"):
        d = pd.read_csv(os.path.join(U, f)); col = next(c for c in d.columns if c.strip().lower() == "symbol")
        out += [s.strip() for s in d[col].astype(str) if s.strip() not in out]
    return out


def rsi(c, n=14):
    d = np.diff(c, prepend=c[0]); up = np.where(d > 0, d, 0.0); dn = np.where(d < 0, -d, 0.0)
    au = pd.Series(up).ewm(alpha=1 / n, adjust=False).mean().to_numpy(); ad = pd.Series(dn).ewm(alpha=1 / n, adjust=False).mean().to_numpy()
    return 100 - 100 / (1 + au / np.where(ad == 0, 1e-12, ad))


def atr(h, l, c, n=14):
    pc = np.r_[c[0], c[:-1]]; tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    return pd.Series(tr).ewm(alpha=1 / n, adjust=False).mean().to_numpy()


def prep(x, sess_start, sess_end, tz_shift=None):
    """add session id, VWAP, SD, bar position; keep regular-session bars only"""
    t = x.index.time
    x = x[(t >= sess_start) & (t < sess_end)].copy()
    x["day"] = x.index.date
    tp = (x.High + x.Low + x.Close) / 3; v = x.Volume.clip(lower=0) + 1e-9
    g = x.groupby("day")
    cv = v.groupby(x.day).cumsum(); ctv = (tp * v).groupby(x.day).cumsum(); ctv2 = (tp * tp * v).groupby(x.day).cumsum()
    x["vwap"] = ctv / cv; x["sd"] = np.sqrt(np.maximum(ctv2 / cv - x.vwap ** 2, 0))
    x["shigh"] = g.High.cummax()
    return x


def resample15(x):
    y = x.resample("15min", label="left", closed="left").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}).dropna()
    return y


def s1(x, end, cost):
    """15m bars (already prepped)"""
    o, h, l, c = (x[k].to_numpy() for k in ("Open", "High", "Low", "Close")); vw = x.vwap.to_numpy(); sh = x.shigh.to_numpy()
    r = rsi(c); a = atr(h, l, c); day = x.day.to_numpy(); tm = x.index.time; n = len(c); T = []; i = 15
    while i < n - 1:
        if c[i] > vw[i] and r[i - 1] < 30 <= r[i] and tm[i] < end and day[i + 1] == day[i] and tm[i + 1] < end:
            j = i + 1; e = o[j]; st = c[i] - 1.5 * a[i]; tgt = sh[i]
            if st >= e:
                i += 1; continue
            out = None
            for q in range(j, n):
                if day[q] != day[i] or tm[q] >= end:
                    out = (q, o[q] if day[q] == day[i] else c[q - 1]); break
                if l[q] <= st:
                    out = (q, min(o[q], st) if q > j else st); break
                if tgt > e and h[q] >= tgt:
                    out = (q, max(o[q], tgt) if q > j else tgt); break
                if r[q] >= 65 and q + 1 < n:
                    out = (q + 1, o[q + 1] if day[q + 1] == day[i] else c[q]); break
            if out is None:
                break
            k, px = out; R = e - st
            T.append((x.index[j], (px - e) / R, (px - e - cost * e) / R, (px / e - 1 - cost) * 100))
            i = k
        i += 1
    return T


def s2(x, w0, w1, end, cost):
    o, h, l, c, v = (x[k].to_numpy() for k in ("Open", "High", "Low", "Close", "Volume")); vw = x.vwap.to_numpy(); sd = x.sd.to_numpy()
    vs = pd.Series(v).rolling(20, min_periods=20).mean().to_numpy(); a = atr(h, l, c); day = x.day.to_numpy(); tm = x.index.time
    n = len(c); T = []; i = 25
    up, dn = vw + 2 * sd, vw - 2 * sd
    while i < n - 1:
        if not (w0 <= tm[i] <= w1) or day[i + 1] != day[i] or not np.isfinite(vs[i]) or sd[i] <= 0:
            i += 1; continue
        side = 0
        if h[i - 1] > up[i - 1] and c[i] < up[i] and v[i] < 0.8 * vs[i]:
            side = -1
        elif l[i - 1] < dn[i - 1] and c[i] > dn[i] and v[i] < 0.8 * vs[i]:
            side = 1
        if not side:
            i += 1; continue
        j = i + 1; e = o[j]
        st = (h[i - 4:i + 1].max() + a[i]) if side < 0 else (l[i - 4:i + 1].min() - a[i])
        R = (st - e) if side < 0 else (e - st)
        if R <= 0:
            i += 1; continue
        out = None
        for q in range(j, n):
            if day[q] != day[i] or tm[q] >= end:
                out = (q, o[q] if day[q] == day[i] else c[q - 1]); break
            tg = vw[q - 1]
            if side < 0:
                if h[q] >= st:
                    out = (q, max(o[q], st) if q > j else st); break
                if l[q] <= tg and tg < e:
                    out = (q, min(o[q], tg) if q > j else tg); break
            else:
                if l[q] <= st:
                    out = (q, min(o[q], st) if q > j else st); break
                if h[q] >= tg and tg > e:
                    out = (q, max(o[q], tg) if q > j else tg); break
        if out is None:
            break
        k, px = out; g = (px - e) * side
        T.append((x.index[j], g / R, (g - cost * e) / R, (g / e - cost) * 100))
        i = k + 1
    return T


def s3(x, cost):
    T = []
    for d, y in x.groupby("day"):
        if len(y) < 10:
            continue
        o, h, l, c = (y[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
        hi, lo = h[:3].max(), l[:3].min(); mid = (hi + lo) / 2
        if hi <= lo:
            continue
        side = 0
        for q in range(3, len(c)):
            ul, dl = h[q] > hi, l[q] < lo
            if ul and dl:
                side = 0; break                      # both sides in one bar: skip the day (ambiguous)
            if ul or dl:
                side = 1 if ul else -1; j = q; break
        if not side:
            continue
        e = max(o[j], hi) if side > 0 else min(o[j], lo); R = abs(e - mid); tg = e + side * R; px = c[-1]
        if R <= 0:
            continue
        for q in range(j, len(c)):
            if q == j:                               # entry bar: the order of its high and low is unknown -> judge by its close
                if (side > 0 and c[q] <= mid) or (side < 0 and c[q] >= mid):
                    px = mid; break
                if (side > 0 and c[q] >= tg) or (side < 0 and c[q] <= tg):
                    px = tg; break
                continue
            if (side > 0 and l[q] <= mid) or (side < 0 and h[q] >= mid):
                px = mid if q == j else (min(o[q], mid) if side > 0 else max(o[q], mid)); break
            if (side > 0 and h[q] >= tg) or (side < 0 and l[q] <= tg):
                px = tg if q == j else (max(o[q], tg) if side > 0 else min(o[q], tg)); break
        g = (px - e) * side
        T.append((y.index[j], g / R, (g - cost * e) / R, (g / e - cost) * 100))
    return T


def rep(lab, T):
    if not T:
        print(f"R| {lab:34s}: no trades"); return
    a = np.array([t[1:] for t in T], float)
    print(f"R| {lab:34s}: {len(a):6d} trades  won {100 * (a[:, 2] > 0).mean():3.0f}% (gross {100 * (a[:, 0] > 0).mean():3.0f}%)  "
          f"gross {a[:, 0].mean():+.3f}R  net {a[:, 1].mean():+.3f}R  net {a[:, 2].mean():+.3f}% a trade", flush=True)


def run_market(name, D, sess, end_tm, w0, w1, cost, years=False):
    A = {"S1": [], "S2": [], "S3": []}
    for s, x in D.items():
        try:
            p5 = prep(x, *sess)
            p15 = prep(resample15(x), *sess)
            A["S1"] += s1(p15, end_tm, cost); A["S2"] += s2(p5, w0, w1, end_tm, cost); A["S3"] += s3(p5, cost)
        except Exception as ex:  # noqa: BLE001
            print("R| skip", s, str(ex)[:60])
    for k, T in A.items():
        rep(f"{name} {k} all", T)
        if years:
            for y in sorted({t[0].year for t in T}):
                rep(f"{name} {k} {y}", [t for t in T if t[0].year == y])


def main():
    # crypto: UTC day session 00:00-24:00, "15 minutes before close" = 23:45
    D = {s: binance(s, start=date(2025, 6, 1) if PILOT else date(2020, 1, 1)) for s in ("BTCUSDT", "ETHUSDT")}
    run_market("crypto", D, (dtime(0, 0), dtime(23, 59, 59)), dtime(23, 45), dtime(10, 30), dtime(15, 0), 0.001, years=True)
    D = yahoo([s + ".NS" for s in (nse_univ()[:20] if PILOT else nse_univ())], "Asia/Kolkata")
    print("R| nse symbols", len(D), "days", len({d for x in D.values() for d in x.index.date}))
    run_market("nse", D, (dtime(9, 15), dtime(15, 30)), dtime(15, 15), dtime(10, 30), dtime(15, 0), 0.0006)
    D = yahoo(US[:8] if PILOT else US, "America/New_York")
    print("R| us symbols", len(D))
    run_market("us", D, (dtime(9, 30), dtime(16, 0)), dtime(15, 45), dtime(10, 30), dtime(15, 0), 0.0002)


if __name__ == "__main__":
    main()
