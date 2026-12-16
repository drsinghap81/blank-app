"""Edge Scout 17 Dec 2026, P2: gold / silver ratio mean reversion as a pair trade (MCX: SILVERMIC vs GOLDPETAL / GOLDGUINEA).
Public idea (a classic commodity relative-value trade); no rules of Amritpal's own systems.

Prices: Yahoo COMEX front months GC=F (gold), SI=F (silver), PL=F (platinum, check only), 2009 ->. Rupee conversion cancels in the
ratio and in a rupee-neutral pair, so dollar prices are used. Ratio R = gold / silver (daily closes).
Band = SMA(n) of R +/- k x its n-day standard deviation; n = 50 / 100 / 200, k = 1.5 / 2.0 (6 cells).
  R closes above the upper band (silver cheap) -> next day's close: long silver, short gold, equal notional.
  R closes below the lower band (gold cheap)   -> next day's close: long gold, short silver.
  Exit at the next day's close after R closes back across its SMA, or after 60 sessions. One pair at a time, no stop.
Return per trade = long-leg % - short-leg % on one leg's notional (capital = one leg's notional; real margin is less), costs
0.06% per leg round trip = 0.12% per pair trade. Compounded on capital.
Baseline: random entries, same number of trades per period, random side, same holding lengths (200 seeds): median and the share of
seeds the rule beats. Check: platinum / gold ratio with the train-picked n, k.
Train 2010-2022, test 2023 ->, last 12 months. Prints R| lines."""
import numpy as np
import pandas as pd
import yfinance as yf

COST = 0.0012


def yh(t):
    d = yf.download(t, start="2009-01-01", progress=False, auto_adjust=False)
    d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]
    d.index = pd.to_datetime(d.index).tz_localize(None)
    return d["Close"]


def trades(num, den, n, k, maxhold=60):
    """num/den ratio; 'high' = ratio above band -> long den, short num."""
    R = num / den; m = R.rolling(n).mean(); s = R.rolling(n).std()
    up, lo = m + k * s, m - k * s
    idx = R.index; out = []; i = n
    while i < len(idx) - 2:
        side = 0
        if R.iloc[i] > up.iloc[i]:
            side = -1          # short num (gold), long den (silver)
        elif R.iloc[i] < lo.iloc[i]:
            side = +1          # long num, short den
        if not side:
            i += 1; continue
        e = i + 1; j = e; x = None
        while j < len(idx) - 1:
            j += 1
            crossed = (side == -1 and R.iloc[j] <= m.iloc[j]) or (side == +1 and R.iloc[j] >= m.iloc[j])
            if crossed:
                x = min(j + 1, len(idx) - 1); break
            if j - e >= maxhold:
                x = j; break
        if x is None:
            x = len(idx) - 1
        rn = num.iloc[x] / num.iloc[e] - 1; rd = den.iloc[x] / den.iloc[e] - 1
        out.append((idx[e], idx[x], side, side * (rn - rd) - COST, x - e))
        i = x + 1
    return pd.DataFrame(out, columns=["entry", "exit", "side", "ret", "days"])


def st(T, a, b):
    Z = T[(T.entry >= a) & (T.entry < b)]
    if not len(Z):
        return None
    eq = (1 + Z.ret).cumprod(); yrs = max((b - a).days, 180) / 365.25
    cagr = eq.iloc[-1] ** (1 / yrs) - 1; dd = (eq / eq.cummax().clip(lower=1) - 1).min()
    run = mx = 0
    for v in Z.ret:
        run = run + 1 if v < 0 else 0; mx = max(mx, run)
    return dict(n=len(Z), win=(Z.ret > 0).mean(), avg=Z.ret.mean(), cagr=cagr, dd=dd, rdd=cagr / abs(dd) if dd < 0 else np.nan, run=mx,
                tot=eq.iloc[-1] - 1)


def fmt(s):
    if s is None:
        return "-"
    return f"{s['n']} tr win {s['win'] * 100:.0f}% avg {s['avg'] * 100:+.2f}% CAGR {s['cagr'] * 100:+.1f}% DD {s['dd'] * 100:.1f}% r/dd {s['rdd']:.2f} run {s['run']}"


def main():
    g, s, p = yh("GC=F"), yh("SI=F"), yh("PL=F")
    df = pd.concat([g, s, p], axis=1, keys=["g", "s", "p"]).dropna()
    df = df[(df > 0).all(axis=1)]
    end = df.index[-1]
    print(f"R| data {df.index[0].date()} .. {end.date()} ({len(df)} days); G/S ratio now {df.g.iloc[-1] / df.s.iloc[-1]:.1f}", flush=True)
    P = {"train 2010-22": (pd.Timestamp("2010-01-01"), pd.Timestamp("2023-01-01")),
         "test 2023+": (pd.Timestamp("2023-01-01"), end + pd.Timedelta(days=1)),
         "last 12m": (end - pd.DateOffset(years=1), end + pd.Timedelta(days=1))}
    best = None
    for n in (50, 100, 200):
        for k in (1.5, 2.0):
            T = trades(df.g, df.s, n, k)
            res = {per: st(T, a, b) for per, (a, b) in P.items()}
            yrs = " ".join(f"{y}:{((1 + T[T.entry.dt.year == y].ret).prod() - 1) * 100:+.0f}" for y in sorted(set(T.entry.dt.year), reverse=True))
            sides = f"long-silver avg {T[T.side == -1].ret.mean() * 100:+.2f}% ({(T.side == -1).sum()}) long-gold avg {T[T.side == 1].ret.mean() * 100:+.2f}% ({(T.side == 1).sum()})"
            print(f"R| G/S n{n} k{k} | " + " | ".join(f"{per}: {fmt(v)}" for per, v in res.items()) + f" | {sides} | years {yrs}", flush=True)
            tr = res["train 2010-22"]
            if tr and (best is None or tr["rdd"] > best[2]):
                best = (n, k, tr["rdd"], T)
    n, k, _, T = best
    print(f"R| TRAIN PICK n{n} k{k}", flush=True)
    # random baseline: same trades per period, random dates / side / same holding lengths
    rs = np.random.default_rng(7); idx = df.index
    for per, (a, b) in P.items():
        Z = T[(T.entry >= a) & (T.entry < b)]
        if not len(Z):
            continue
        real = st(T, a, b)["tot"]; tots = []
        pos = np.where((idx >= a) & (idx < b))[0]
        for _ in range(200):
            rr = []
            for hd in Z.days:
                e = rs.choice(pos); x = min(e + max(int(hd), 1), len(idx) - 1); sd = rs.choice([-1, 1])
                rr.append(sd * ((df.g.iloc[x] / df.g.iloc[e] - 1) - (df.s.iloc[x] / df.s.iloc[e] - 1)) - COST)
            tots.append(np.prod(1 + np.array(rr)) - 1)
        print(f"R| random baseline {per}: rule total {real * 100:+.1f}% vs random median {np.median(tots) * 100:+.1f}% (p90 {np.percentile(tots, 90) * 100:+.1f}%); rule beats {np.mean(np.array(tots) < real) * 100:.0f}% of seeds", flush=True)
    TP = trades(df.g, df.p, n, k)
    print(f"R| CHECK platinum/gold n{n} k{k} (ratio gold/platinum) | " + " | ".join(f"{per}: {fmt(st(TP, a, b))}" for per, (a, b) in P.items()), flush=True)


if __name__ == "__main__":
    main()
