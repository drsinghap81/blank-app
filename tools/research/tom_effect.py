"""Edge Scout 13 Dec 2026, P1: turn-of-the-month effect (Ariel 1987; Lakonishok & Smidt 1988; McConnell & Xu 2008).
Long the index (futures proxy) from the close before trading day -N of a month to the close of trading day +M of the
next month; flat otherwise (cash earns nothing). Indian futures pay carry 6.5%/yr while held (futures premium decays).
Costs per round trip: Nifty 0.02% + 1 pt, Bank Nifty 0.02% + 3 pts, SPY 0.02%; S&P 500 index (1990+) 0.02%.
Baselines: same holding length from a random start day each month (100 seeds), the rest-of-month days, buy and hold.
Window chosen on 2008-22 (train); 2023+ and the last 12 months reported untouched."""
import numpy as np
import pandas as pd
import yfinance as yf

WINDOWS = [(1, 3), (2, 3), (1, 4), (3, 3), (1, 2)]
MK = {"NIFTY": ("^NSEI", 0.0002, 1.0, 0.065), "BANKNIFTY": ("^NSEBANK", 0.0002, 3.0, 0.065),
      "SPY": ("SPY", 0.0002, 0.0, 0.0), "SP500": ("^GSPC", 0.0002, 0.0, 0.0)}


def load(t):
    d = yf.download(t, start="1990-01-01", auto_adjust=True, progress=False)["Close"].squeeze().dropna()
    d.index = pd.to_datetime(d.index).tz_localize(None)
    return d[d > 0]


def trades_for(c, n, m):
    """List of (entry_idx, exit_idx): entry at close of the day before day -n (i.e. day -(n+1) close), exit day +m."""
    idx = c.index; ym = idx.to_period("M"); out = []
    starts = np.flatnonzero(ym[1:] != ym[:-1]) + 1          # first trading day of each month
    for s in starts:
        e = s - n - 1; x = s + m - 1
        if e >= 0 and x < len(c):
            out.append((e, x))
    return out


def rand_trades(c, length, rng):
    idx = c.index; ym = idx.to_period("M"); out = []
    starts = list(np.flatnonzero(ym[1:] != ym[:-1]) + 1)
    for a, b in zip(starts[:-1], starts[1:]):
        if b - a > length + 1:
            e = int(rng.integers(a, b - length)); out.append((e, e + length))
    return out


def equity(c, tr, cost, pts, carry):
    r = pd.Series(0.0, index=c.index); rows = []
    cv = c.values
    for e, x in tr:
        days = (c.index[x] - c.index[e]).days
        g = cv[x] / cv[e] - 1 - cost - pts * 2 / cv[e] - carry * days / 365
        rows.append((c.index[x], g, np.nan))
        r.iloc[x] += g                                     # booked at exit (positions never overlap)
    eq = (1 + r).cumprod()
    # daily mark-to-market version for drawdown
    dm = pd.Series(0.0, index=c.index)
    for e, x in tr:
        seg = c.iloc[e:x + 1].pct_change().iloc[1:]
        dm.loc[seg.index] = seg.values
        dm.loc[c.index[x]] -= cost + pts * 2 / cv[e] + carry * (c.index[x] - c.index[e]).days / 365
    eqd = (1 + dm).cumprod()
    return eqd, pd.DataFrame(rows, columns=["d", "r", "R"])


def st(eq, tr, a, b):
    e = eq[(eq.index >= a) & (eq.index <= b)]
    if len(e) < 20:
        return None
    t = tr[(tr.d >= a) & (tr.d <= b)]
    yrs = (e.index[-1] - e.index[0]).days / 365.25
    cagr = (e.iloc[-1] / e.iloc[0]) ** (1 / yrs) - 1; dd = (e / e.cummax() - 1).min()
    return dict(cagr=cagr, dd=dd, mar=cagr / abs(dd) if dd else 0, n=len(t), avg=t.r.mean() if len(t) else 0,
                win=(t.r > 0).mean() if len(t) else 0)


def fmt(s):
    if not s:
        return "n/a"
    return (f"CAGR {s['cagr'] * 100:+.1f}% DD {s['dd'] * 100:.1f}% MAR {s['mar']:.2f} trades {s['n']} "
            f"avg {s['avg'] * 100:+.2f}% win {s['win'] * 100:.0f}%")


def by_year(eq, y0):
    out = []
    for Y in range(eq.index[-1].year, y0 - 1, -1):
        s = eq[eq.index.year == Y]; p = eq[eq.index.year == Y - 1]
        if len(s) > 5:
            out.append(f"{Y} {(s.iloc[-1] / (p.iloc[-1] if len(p) else s.iloc[0]) - 1) * 100:+.1f}")
    return ", ".join(out)


def main():
    for name, (tk, cost, pts, carry) in MK.items():
        c = load(tk)
        t0 = pd.Timestamp("2008-01-01") if name != "SP500" else pd.Timestamp("1990-01-01")
        c = c[c.index >= t0 - pd.Timedelta(days=40)]
        end = c.index[-1]
        W = [("last 12m", end - pd.Timedelta(days=365), end), ("2023+ (test)", pd.Timestamp("2023-01-01"), end),
             ("train", t0, pd.Timestamp("2022-12-31"))]
        print(f"R| {name} {tk} {c.index[0].date()} to {end.date()}", flush=True)
        best = None; res = {}
        for n, m in WINDOWS:
            eq, tr = equity(c, trades_for(c, n, m), cost, pts, carry); res[(n, m)] = (eq, tr)
            s = st(eq, tr, t0, pd.Timestamp("2022-12-31"))
            if best is None or s["mar"] > best[1]:
                best = ((n, m), s["mar"])
            for w, a, b in W:
                print(f"R| {name} ToM -{n}/+{m} | {w}: {fmt(st(eq, tr, a, b))}", flush=True)
        (n, m) = best[0]; eq, tr = res[(n, m)]
        print(f"R| {name} CHOSEN on train: -{n}/+{m} | by year: {by_year(eq, t0.year)}", flush=True)
        L = n + m
        # random-start baseline: 100 seeds, same length
        for w, a, b in W:
            vals = []
            for sd in range(100):
                e2, t2 = equity(c, rand_trades(c, L, np.random.default_rng(sd)), cost, pts, carry)
                vals.append(st(e2, t2, a, b))
            vals = [v for v in vals if v]
            if vals:
                ca = np.array([v["cagr"] for v in vals]); av = np.array([v["avg"] for v in vals])
                me = st(eq, tr, a, b)
                pct = (ca < me["cagr"]).mean() * 100 if me else np.nan
                print(f"R| {name} random {L}-day window x100 | {w}: CAGR median {np.median(ca) * 100:+.1f}% "
                      f"(5-95% {np.percentile(ca, 5) * 100:+.1f} to {np.percentile(ca, 95) * 100:+.1f}) avg/trade "
                      f"{np.median(av) * 100:+.2f}% | chosen ToM beats {pct:.0f}% of seeds", flush=True)
        # rest of month and buy and hold
        inn = pd.Series(False, index=c.index)
        for e, x in trades_for(c, n, m):
            inn.iloc[e + 1:x + 1] = True
        dr = c.pct_change().fillna(0)
        carry_d = carry / 252
        rest = (1 + (dr - carry_d).where(~inn, 0)).cumprod()
        bh = (1 + dr - carry_d).cumprod()
        for w, a, b in W:
            for lab, e in (("rest-of-month", rest), ("buy and hold (minus carry)", bh)):
                s = st(e, pd.DataFrame(columns=["d", "r", "R"]), a, b)
                print(f"R| {name} {lab} | {w}: " + (f"CAGR {s['cagr'] * 100:+.1f}% DD {s['dd'] * 100:.1f}% MAR {s['mar']:.2f}" if s else "n/a"), flush=True)
        print(f"R| {name} buy and hold by year: {by_year(bh, t0.year)}", flush=True)
        print(f"R| {name} share of days in market {inn.mean() * 100:.0f}%; avg daily ret in window "
              f"{dr[inn].mean() * 1e4:+.1f} bp vs outside {dr[~inn].mean() * 1e4:+.1f} bp", flush=True)
        mo = eq.resample("ME").last().pct_change().dropna(); mb = bh.resample("ME").last().pct_change().dropna()
        print(f"R| {name} monthly corr ToM vs buy and hold {mo.corr(mb):.2f}", flush=True)


if __name__ == "__main__":
    main()
