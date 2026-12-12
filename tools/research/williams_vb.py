"""Edge Scout 12 Dec 2026, P4: Larry Williams volatility breakout (Long-Term Secrets to Short-Term Trading):
buy-stop at today's open + k x yesterday's range; shorts mirror at open - k x range.
Stop = entry -/+ s x yesterday's range, s = 1.0 / 1.5 (0.5 sits above the open when k >= 0.5, so daily bars cannot order it). Exit: 'close' = today's close; 'bail' = the first open showing a profit
(max 5 days, then that day's close). A day that touches entry and stop counts the stop. A day that triggers both
long and short entries counts both as stopped (conservative). Roll days (contract changes) are skipped.
Instruments: Nifty and Bank Nifty near-month futures (data/futures), BTC-USD and ETH-USD daily (Yahoo).
Costs per round trip: Nifty 0.02% + 1 pt, Bank Nifty 0.02% + 3 pts, crypto 0.15%.
k / s / exit chosen on the train years (futures 2010-22, crypto 2018-22); 2023+ and the last 12 months untouched.
Baseline: enter at every open (k = 0) with the same stop and exit. Equity at 1% risk per trade, one trade at a time."""
import numpy as np
import pandas as pd
import yfinance as yf


def load():
    out = {}
    for name, f, pts in (("NIFTY fut", "data/futures/NIFTY.csv", 1.0), ("BANKNIFTY fut", "data/futures/BANKNIFTY.csv", 3.0)):
        d = pd.read_csv(f, parse_dates=["Date"]).set_index("Date").sort_index()
        d = d[d.index >= "2009-06-01"]
        roll = d["Expiry"].ne(d["Expiry"].shift(1))
        out[name] = (d[["Open", "High", "Low", "Close"]].astype(float), roll.values, 0.0002, pts, pd.Timestamp("2010-01-01"))
    for t in ("BTC-USD", "ETH-USD"):
        d = yf.download(t, start="2017-06-01", auto_adjust=True, progress=False)
        d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]
        d.index = pd.to_datetime(d.index).tz_localize(None)
        out[t] = (d[["Open", "High", "Low", "Close"]].astype(float).dropna(), np.zeros(len(d), bool), 0.0015, 0.0, pd.Timestamp("2018-01-01"))
    return out


def sim(df, roll, cpct, cpts, k, s, exitm, side):
    o, h, l, c = (df[x].values for x in ("Open", "High", "Low", "Close"))
    idx = df.index; n = len(c); T = []; i = 1
    while i < n:
        rng = h[i - 1] - l[i - 1]
        if roll[i] or (i >= 1 and roll[i - 1] and exitm == "bail") or rng <= 0 or np.isnan(o[i]):
            i += 1; continue
        lv, sv = o[i] + k * rng, o[i] - k * rng
        lt = side in ("long", "both") and h[i] >= lv and (k > 0 or True)
        st = side == "both" and l[i] <= sv
        if k == 0:                                      # baseline: in at the open, long side only
            lt, st = side in ("long", "both"), False
        if lt and st:                                   # both triggered: count both stopped
            for e, stp in ((max(o[i], lv), max(o[i], lv) - s * rng), (min(o[i], sv), min(o[i], sv) + s * rng)):
                risk = abs(e - stp); cost = cpct * e + cpts
                T.append((idx[i], (-risk - cost) / risk))
            i += 1; continue
        if not (lt or st):
            i += 1; continue
        d = 1 if lt else -1
        e = max(o[i], lv) if d == 1 else min(o[i], sv)
        if k == 0:
            e = o[i]
        stp = e - d * s * rng; risk = s * rng; cost = cpct * e + cpts
        stopped = (l[i] <= stp) if d == 1 else (h[i] >= stp)
        if stopped:
            T.append((idx[i], (-risk - cost) / risk)); i += 1; continue
        if exitm == "close":
            T.append((idx[i], (d * (c[i] - e) - cost) / risk)); i += 1; continue
        j = i + 1; xp = None
        while j < n and j <= i + 5:
            if roll[j]:
                xp = c[j - 1]; break
            if d * (o[j] - e) > 0:
                xp = o[j]; break
            if (d == 1 and o[j] <= stp) or (d == -1 and o[j] >= stp):
                xp = o[j]; break
            if (d == 1 and l[j] <= stp) or (d == -1 and h[j] >= stp):
                xp = stp; break
            if j == i + 5:
                xp = c[j]; break
            j += 1
        if xp is None:
            xp = c[min(j, n - 1)]
        T.append((idx[i], (d * (xp - e) - cost) / risk)); i = max(j, i + 1)
    return pd.DataFrame(T, columns=["d", "R"])


def summ(T, a, b, risk=0.01):
    t = T[(T.d >= a) & (T.d <= b)]
    if not len(t):
        return "n 0"
    eq = (1 + risk * t.R).cumprod(); yrs = max(0.1, (b - a).days / 365.25)
    cagr = eq.iloc[-1] ** (1 / yrs) - 1; dd = (eq / eq.cummax() - 1).min()
    run = worst = 0
    for r in t.R:
        run = run + 1 if r <= 0 else 0; worst = max(worst, run)
    return (f"n {len(t)} avgR {t.R.mean():+.3f} win {100 * (t.R > 0).mean():.0f}% loss-run {worst} "
            f"@1%: CAGR {cagr * 100:+.1f}% DD {dd * 100:.1f}% MAR {cagr / abs(dd) if dd else 0:.2f}")


def main():
    D = load()
    for name, (df, roll, cpct, cpts, t0) in D.items():
        end = df.index[-1]; te = pd.Timestamp("2023-01-01"); tr1 = pd.Timestamp("2022-12-31")
        print(f"R| {name} bars {len(df)} {df.index[0].date()} to {end.date()}", flush=True)
        best = None
        for side in ("long", "both"):
            for exitm in ("close", "bail"):
                for s in (1.0, 1.5):
                    for k in (0.5, 0.6, 0.7, 0.8):
                        T = sim(df, roll, cpct, cpts, k, s, exitm, side)
                        trn = T[(T.d >= t0) & (T.d <= tr1)]
                        print(f"R| {name} {side} {exitm} k{k} s{s} | train {summ(T, t0, tr1)} | test 2023+ {summ(T, te, end)} | last12m {summ(T, end - pd.Timedelta(days=365), end)}", flush=True)
                        if len(trn) >= 80 and (best is None or trn.R.mean() > best[0]):
                            best = (trn.R.mean(), side, exitm, s, k)
                    Tb = sim(df, roll, cpct, cpts, 0.0, s, exitm, "long")
                    print(f"R| {name} BASELINE every open long {exitm} s{s} | train {summ(Tb, t0, tr1)} | test 2023+ {summ(Tb, te, end)} | last12m {summ(Tb, end - pd.Timedelta(days=365), end)}", flush=True)
        if best:
            _, side, exitm, s, k = best
            T = sim(df, roll, cpct, cpts, k, s, exitm, side)
            by = []
            for Y in range(end.year, t0.year - 1, -1):
                t = T[T.d.dt.year == Y]
                if len(t):
                    by.append(f"{Y} {t.R.sum():+.1f}R/{len(t)}")
            print(f"R| {name} CHOSEN on train: {side} {exitm} k{k} s{s} | test 2023+ {summ(T, te, end)} | last12m {summ(T, end - pd.Timedelta(days=365), end)}", flush=True)
            print(f"R| {name} CHOSEN by year: {', '.join(by)}", flush=True)


if __name__ == "__main__":
    main()
