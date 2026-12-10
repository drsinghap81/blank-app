"""BTC / ETH 5-minute "flat 20 & 200 SMA squeeze breakout" (5 Dec 2026, Amritpal: "200 and 20 sma are almost flat and near, a 5 min candle
closes above or below both. Buy or sell below high or low of that. 1:3 or 1:2").
Data: Binance USDT-M perpetual 5m klines (data.binance.vision monthly zips), 2020-01 .. last full month.
Setup bar: close above BOTH SMAs (long) / below both (short), the previous close was not (fresh), and
  flat  = |SMA200 now / SMA200 24 bars (2h) ago - 1| <= F2  and |SMA20 now / SMA20 6 bars ago - 1| <= F1
  near  = |SMA20 / SMA200 - 1| <= G
Entry: stop order 1 tick past the setup bar's high (long) / low (short), valid 3 bars; cancelled if the other side breaks first.
Stop: the setup bar's low (long) / high (short); skipped if the risk is under 0.1% or over 1.5% of price. Target 2R or 3R.
Same-bar stop + target -> counted as a stop. Costs: taker 0.05% a side (0.10% round trip), also shown at maker 0.02% a side.
Results in R per trade and % per year at 1% risk a trade, newest first. R| lines. PILOT: BTC, last 6 months."""
import io, os, zipfile, urllib.request
from datetime import date
import numpy as np, pandas as pd

def months(start, end):
    y, m = start
    while (y, m) <= end:
        yield y, m
        m += 1
        if m > 12:
            y, m = y + 1, 1

def load(sym, start):
    t = date.today(); last = (t.year, t.month - 1) if t.month > 1 else (t.year - 1, 12); out = []
    for y, m in months(start, last):
        u = f"https://data.binance.vision/data/futures/um/monthly/klines/{sym}/5m/{sym}-5m-{y}-{m:02d}.zip"
        try:
            z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(u, timeout=60).read()))
            d = pd.read_csv(z.open(z.namelist()[0]), header=None, usecols=[0, 1, 2, 3, 4, 5])
            d = d[pd.to_numeric(d[0], errors="coerce").notna()].astype(float)
            out.append(d)
        except Exception as ex:  # noqa: BLE001
            print(f"R| {sym} {y}-{m:02d} missing ({str(ex)[:40]})", flush=True)
    d = pd.concat(out); d.columns = ["t", "o", "h", "l", "c", "v"]; d["t"] = pd.to_datetime(d.t, unit="ms")
    return d.drop_duplicates("t").set_index("t").sort_index()

def trades(d, F1, F2, G, rr, side_ok=("L", "S"), wide=None, surge=None, trend=False, minr=None, hours=None, weekdays=False, bb=None, part=None, be=False, bbx=None, ema=None, vwap=False, bbstop=None, f2w=None, bwq=0.2, bwn=480, sqw=10):
    # f2w (6 Dec 2026, Amritpal: "200 sma 0.3% (falling could have aided the decision)"): the 200 SMA may move up to f2w over 2h when it
    # moves IN the trade's direction (falling for shorts, rising for longs); against the trade it must stay within F2.
    c, h, l = d.c.values, d.h.values, d.l.values; n = len(c)
    s20 = d.c.rolling(20).mean().values; s200 = d.c.rolling(200).mean().values
    o = d.o.values; body = np.abs(d.c.values - o); avgb = pd.Series(body).rolling(50).mean().values
    end_h = ((d.index + (d.index[1] - d.index[0])).hour).values; wd = d.index.weekday.values     # UTC hour at the setup candle's close
    if bb or bbx or bbstop:     # 5 Dec 2026: Bollinger(20, 2) walk candle after a squeeze that has started to expand
        sd = d.c.rolling(20).std().values; up, dn = s20 + 2 * sd, s20 - 2 * sd; bw = pd.Series(4 * sd / s20)
        low = bw <= bw.rolling(bwn).quantile(bwq); sq = low.rolling(sqw).max().fillna(0).values.astype(bool); bwv = bw.values   # 10 Dec: bwq/bwn/sqw testable (live 0.2/480/10)
    e5 = d.c.ewm(span=5, adjust=False).mean().values
    if vwap:    # 5 Dec 2026: session VWAP from 00:00 UTC (typical price x volume)
        tp = (d.h + d.l + d.c) / 3 * d.v; day = d.index.floor("D")
        vw = (tp.groupby(day).cumsum() / d.v.groupby(day).cumsum()).values
    out = []; i = 230; busy = 0
    while i < n - 4:
        if i < busy:
            i += 1; continue
        f = abs(s200[i] / s200[i - 24] - 1) <= max(F2, f2w or 0) and abs(s20[i] / s20[i - 6] - 1) <= F1 and abs(s20[i] / s200[i] - 1) <= G
        if not f:
            i += 1; continue
        hi, lo = max(s20[i], s200[i]), min(s20[i], s200[i]); prev_hi, prev_lo = max(s20[i - 1], s200[i - 1]), min(s20[i - 1], s200[i - 1])
        side = "L" if c[i] > hi and not c[i - 1] > prev_hi else "S" if c[i] < lo and not c[i - 1] < prev_lo else None
        if not side or side not in side_ok or (surge and not body[i] >= surge * avgb[i - 1]):
            i += 1; continue
        if f2w:
            sl2 = s200[i] / s200[i - 24] - 1
            if not (abs(sl2) <= F2 or (side == "S" and -f2w <= sl2 < 0) or (side == "L" and 0 < sl2 <= f2w)):
                i += 1; continue
        if (hours is not None and end_h[i] not in hours) or (weekdays and wd[i] >= 5):
            i += 1; continue
        if bb:
            walk = (c[i] >= up[i]) if side == "L" else (c[i] <= dn[i]); expd = sq[i] and bwv[i] > bwv[i - 1]
            if (bb in ("walk", "both") and not walk) or (bb in ("sqz", "both") and not expd):
                i += 1; continue
        if vwap and not ((side == "L" and c[i] > vw[i]) or (side == "S" and c[i] < vw[i])):
            i += 1; continue
        if trend and ((side == "L" and s200[i] < s200[i - 24]) or (side == "S" and s200[i] > s200[i - 24])):   # 5 Dec: trade with the 200's slope only
            i += 1; continue
        ent = h[i] * 1.00001 if side == "L" else l[i] * 0.99999; stp = l[i] if side == "L" else h[i]
        if bbstop:   # 5 Dec 2026 (Amritpal: "move SL to upper or lower BB"): stop at the opposite band; "trail" also moves it with that band
            stp = dn[i] if side == "L" else up[i]
            if (side == "L" and stp >= ent) or (side == "S" and stp <= ent): i += 1; continue
        risk = abs(ent - stp)
        if not ((minr or float(os.environ.get("MINR", "0.001"))) <= risk / ent <= 0.04):
            i += 1; continue
        tgt = ent + rr * risk if side == "L" else ent - rr * risk; j0 = None
        for j in range(i + 1, min(i + 4, n)):
            if side == "L":
                if l[j] <= stp: break
                if h[j] >= ent: j0 = j; break
            else:
                if h[j] >= stp: break
                if l[j] <= ent: j0 = j; break
        if j0 is None:
            i += 1; continue
        res = None
        if wide:      # "enter near, take profits away": exit at the close once SMA20 and SMA200 are W apart (or the stop)
            bank = 0.0; sl = stp; frac = 1.0   # part=k: half off at k R (5 Dec 2026); be: then the rest's stop moves to entry
            ptg = None if not part else (ent + part * risk if side == "L" else ent - part * risk)
            for j in range(j0, n):
                if (side == "L" and l[j] <= sl) or (side == "S" and h[j] >= sl):
                    res = bank + frac * ((sl - ent) if side == "L" else (ent - sl)) / risk; break
                if ptg is not None and frac == 1.0 and j > j0 and ((side == "L" and h[j] >= ptg) or (side == "S" and l[j] <= ptg)):
                    bank = 0.5 * part; frac = 0.5
                    if be: sl = ent
                if bbstop == "trail" and not np.isnan(dn[j]):
                    sl = max(sl, dn[j]) if side == "L" else min(sl, up[j])
                if ema and j > j0 and ((side == "L" and c[j] < e5[j]) or (side == "S" and c[j] > e5[j])):
                    res = bank + frac * ((c[j] - ent) if side == "L" else (ent - c[j])) / risk; break   # 5 Dec: option-trader 5 EMA close exit
                if bbx and j > j0 and ((bbx == "band" and ((side == "L" and c[j] < up[j]) or (side == "S" and c[j] > dn[j])))
                                       or (bbx == "mid" and ((side == "L" and c[j] < s20[j]) or (side == "S" and c[j] > s20[j])))):
                    res = bank + frac * ((c[j] - ent) if side == "L" else (ent - c[j])) / risk; break   # 5 Dec: ride the band walk
                if wide and j > j0 and abs(s20[j] / s200[j] - 1) >= wide:
                    res = bank + frac * ((c[j] - ent) if side == "L" else (ent - c[j])) / risk; break
            if res is None:
                break
            out.append(dict(t=d.index[i], side=side, R=res, riskpct=risk / ent)); busy = j + 1; i = j + 1
            continue
        for j in range(j0, n):
            if side == "L":
                if l[j] <= stp: res = -1.0; break
                if h[j] >= tgt and j > j0 or (j == j0 and h[j] >= tgt and c[j] >= ent and l[j] > stp): res = rr; break
            else:
                if h[j] >= stp: res = -1.0; break
                if l[j] <= tgt and j > j0 or (j == j0 and l[j] <= tgt and c[j] <= ent and h[j] < stp): res = rr; break
        if res is None:
            break
        out.append(dict(t=d.index[i], side=side, R=res, riskpct=risk / ent)); busy = j + 1; i = j + 1
    return pd.DataFrame(out)

def report(sym, d, lab, T):
    if not len(T):
        print(f"R| {sym} {lab}: no trades", flush=True); return
    for fee, nm in ((0.0005, "taker"), (0.0002, "maker"), (0.0, "no costs")):
        r = T.R - 2 * fee / T.riskpct                  # costs in R
        yrs = (d.index[-1] - d.index[230]).days / 365.25
        eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
        by = r.groupby(T.t.dt.year).sum()
        rec = r[T.t >= d.index[-1] - pd.Timedelta(days=365)]
        print(f"R| {sym} {lab} [{nm}] | {len(T)} tr ({len(T) / yrs:.0f}/yr) won {(T.R > 0).mean() * 100:.0f}% | avg {r.mean():+.3f}R | {r.sum() / yrs:+.0f}R/yr "
              f"(at 1% risk ~{r.sum() / yrs:+.0f}%/yr) | worst run {dd:+.0f}R | last 12m {rec.sum():+.0f}R | longs {r[T.side == 'L'].sum():+.0f}R shorts {r[T.side == 'S'].sum():+.0f}R | "
              f"by year {', '.join(f'{y} {v:+.0f}' for y, v in sorted(by.items(), reverse=True))}", flush=True)

if __name__ == "__main__":
    pilot = bool(os.environ.get("PILOT"))
    for sym in (("BTCUSDT",) if pilot else ("BTCUSDT", "ETHUSDT")):
        d = load(sym, (2026, 5) if pilot else (2020, 1))
        TF = os.environ.get("TF")
        if TF:      # 5 Dec 2026: same rules on bigger candles (costs are a smaller share of the candle-sized stop)
            d = d.resample(TF).agg(dict(o="first", h="max", l="min", c="last")).dropna()
        print(f"R| {sym}: {len(d)} bars {d.index[0]} .. {d.index[-1]}", flush=True)
        MODE = os.environ.get("MODE", "rr")
        for F1, F2, G in ((0.001, 0.002, 0.002), (0.0015, 0.003, 0.003), (0.0007, 0.0015, 0.0015)):
            if MODE == "rr":
                for rr in (2, 3):
                    report(sym, d, f"flat20<={F1 * 100:.2f}%/30m flat200<={F2 * 100:.2f}%/2h near<={G * 100:.2f}% 1:{rr}", trades(d, F1, F2, G, rr))
            else:
                for W in (0.006, 0.01, 0.02):
                    for sg in (None, 1.5):
                        report(sym, d, f"near<={G * 100:.2f}% {'power-surge body>=1.5x ' if sg else ''}exit when 20/200 apart >= {W * 100:.1f}%", trades(d, F1, F2, G, 0, wide=W, surge=sg))
