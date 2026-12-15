"""Edge Scout 16 Dec 2026, R1 (Amritpal's request: read an options book): three of Euan Sinclair's published rules
(interview write-up, moontowermeta.com "hard earned trading wisdom") on Nifty / Bank Nifty weekly options.
(a) Weekend short straddle: ATM straddle of the nearest weekly (>= 2 sessions left) sold at a close, bought back at the next
    session's close; weekend / holiday nights (gap >= 3 calendar days) vs ordinary weekday nights (gap 1 day).
    Costs 0.5 pt + 0.5% of premium per leg on entry AND exit.
(b) 20-delta wings to expiry: short 20-delta call, short 20-delta put, short 20-delta strangle (Black-Scholes delta, vol =
    ATM straddle implied vol), from the close of the first session after the previous expiry; settled at intrinsic.
(c) Term structure: front weekly ATM IV vs next expiry ATM IV; sell the front ATM straddle only in contango (front <= next),
    backwardation as the check; baseline every week.
Data: opt-* bhavcopy branches (loader from vrp_weekly.py); index closes from Yahoo. Prints R| lines."""
import numpy as np
import pandas as pd
import yfinance as yf
from math import erf, log, sqrt

from vrp_weekly import LOT, YH, load, summ

N = np.vectorize(lambda x: 0.5 * (1 + erf(x / sqrt(2))))
cin = lambda v: 0.5 + 0.005 * v  # noqa: E731
cout = lambda v: (0.5 + 0.00125 * v) if v > 0 else 0.0  # noqa: E731


def chain(d, t, E):
    x = d[(d.Date == t) & (d.EXPIRY == E)]
    return x[x.TYPE == "CE"].set_index("STRIKE").PX, x[x.TYPE == "PE"].set_index("STRIKE").PX


def atm(ce, pe):
    k = ce.index.intersection(pe.index)
    if len(k) < 5:
        return None
    K = float((ce[k] - pe[k]).abs().idxmin())
    return K, float(ce[K]), float(pe[K])


def nights(d, ix):
    rows = []
    dates = [t for t in sorted(d.Date.unique()) if t in ix.index]
    G = {k: g for k, g in d.groupby("Date")}
    for t, t1 in zip(dates[:-1], dates[1:]):
        g0, g1 = G[t], G.get(t1)
        if g1 is None:
            continue
        exps = sorted(e for e in g0.EXPIRY.unique() if e > t1)
        if not exps:
            continue
        E = exps[0]
        if (pd.Timestamp(E) - pd.Timestamp(t)).days > 10:
            continue
        x0 = g0[g0.EXPIRY == E]
        ce, pe = x0[x0.TYPE == "CE"].set_index("STRIKE").PX, x0[x0.TYPE == "PE"].set_index("STRIKE").PX
        a = atm(ce, pe)
        if a is None:
            continue
        K, c0, p0 = a
        x1 = g1[(g1.EXPIRY == E) & (g1.STRIKE == K)]
        c1 = x1[x1.TYPE == "CE"].PX; p1 = x1[x1.TYPE == "PE"].PX
        if c1.empty or p1.empty:
            continue
        c1, p1 = float(c1.iloc[0]), float(p1.iloc[0])
        pnl = (c0 + p0) - (c1 + p1) - cin(c0) - cin(p0) - cin(c1) - cin(p1)
        gap = (pd.Timestamp(t1) - pd.Timestamp(t)).days
        rows.append(dict(t0=pd.Timestamp(t), E=pd.Timestamp(t1), gap=gap, dow=pd.Timestamp(t).dayofweek, credit=c0 + p0,
                         pnl=pnl, pct=pnl / (c0 + p0) * 100, cap=0.12 * K))
    return pd.DataFrame(rows)


def weeks(d, ix):
    exps = sorted(d.EXPIRY.unique()); dates = np.array(sorted(d.Date.unique())); rows = []
    for i in range(1, len(exps)):
        E0, E = pd.Timestamp(exps[i - 1]), pd.Timestamp(exps[i])
        nx = dates[dates > np.datetime64(E0)]
        if not len(nx):
            continue
        t0 = pd.Timestamp(nx[0]); T = (E - t0).days
        if T < 1 or T > 8 or t0 >= E or t0 not in ix.index or E not in ix.index:
            continue
        ce, pe = chain(d, t0, E)
        a = atm(ce, pe)
        if a is None:
            continue
        K, c, p = a; S0, SE = float(ix[t0]), float(ix[E]); st = c + p
        iv = st / (S0 * 0.8 * np.sqrt(T / 365))
        row = dict(t0=t0, E=E, K=K, credit=st, iv=iv, cap=0.12 * K)
        ic, ip = max(SE - K, 0), max(K - SE, 0)
        row["str"] = st - ic - ip - cin(c) - cin(p) - cout(ic) - cout(ip)
        # (b) 20-delta wings
        tt = max(T, 0.5) / 365; sd = iv * sqrt(tt)
        kc = np.array(ce.index, float); kp = np.array(pe.index, float)
        dc = N((np.log(S0 / kc) + 0.5 * sd * sd) / sd); dp = dc_p = N((np.log(S0 / kp) + 0.5 * sd * sd) / sd) - 1  # noqa: F841
        Kc = kc[np.argmin(np.abs(dc - 0.20))]; Kp = kp[np.argmin(np.abs(dp + 0.20))]
        cc, pp = float(ce[Kc]), float(pe[Kp])
        lc, lp = max(SE - Kc, 0), max(Kp - SE, 0)
        row["c20"] = cc - lc - cin(cc) - cout(lc) if Kc > K else np.nan
        row["p20"] = pp - lp - cin(pp) - cout(lp) if Kp < K else np.nan
        row["s20"] = row["c20"] + row["p20"]
        row["c20_dist"] = Kc / S0 - 1; row["p20_dist"] = Kp / S0 - 1
        # (c) term structure: next expiry ATM IV on the same day
        later = sorted(e for e in d[d.Date == t0].EXPIRY.unique() if pd.Timestamp(e) > E)
        row["iv2"] = np.nan
        if later:
            E2 = pd.Timestamp(later[0]); T2 = (E2 - t0).days
            a2 = atm(*chain(d, t0, E2))
            if a2 is not None and T2 > T:
                row["iv2"] = (a2[1] + a2[2]) / (S0 * 0.8 * np.sqrt(T2 / 365))
        rows.append(row)
    return pd.DataFrame(rows)


def show(sym, name, w, col, lot):
    last = w.E.max(); L12 = last - pd.Timedelta(days=365); out = []
    for lab, part in (("TRAIN", w[w.t0 < "2023-01-01"]), ("TEST", w[w.t0 >= "2023-01-01"]), ("L12", w[w.t0 >= L12])):
        s = summ(part, col, "cap", lot)
        out.append(f"{lab} " + ("n/a" if s is None else
                   f"n {s['n']} win {s['win']:.0f}% avg {s['avg']:+.1f}pt Rs/yr {s['peryr']/1e3:+.0f}k worst {s['worst']/1e3:+.0f}k "
                   f"dd {s['dd']/1e3:+.0f}k r/dd {s['rdd']:.2f} %cap/yr {s['pct']:+.0f} run {s['run']}"))
    yr = w.groupby(w.t0.dt.year)[col].sum() * lot / 1e3
    ys = " ".join(f"{y}:{v:+.0f}k" for y, v in sorted(yr.items(), reverse=True))
    print(f"R| {sym} {name:30s} | " + " | ".join(out) + f" | {ys}", flush=True)


def main():
    D = load()
    print(f"R| option rows {len(D):,} {D.Date.min().date()}..{D.Date.max().date()}", flush=True)
    for sym in ("NIFTY", "BANKNIFTY"):
        ix = yf.download(YH[sym], start="2015-01-01", auto_adjust=False, progress=False)["Close"].squeeze().dropna()
        ix.index = pd.to_datetime(ix.index).tz_localize(None)
        d = D[D.SYMBOL == sym]
        d = d[(d.Date >= "2019-02-01")] if sym == "NIFTY" else d[(d.Date >= "2016-06-01") & (d.Date <= "2024-11-30")]
        lot = LOT[sym]
        # (a) nights
        nt = nights(d, ix).sort_values("t0").reset_index(drop=True)
        print(f"R| {sym} (a) nights {len(nt)}; weekend/holiday {int((nt.gap >= 3).sum())}", flush=True)
        for lab, f in (("a weekend/holiday night", nt.gap >= 3), ("a weekday night (gap 1)", nt.gap == 1),
                       ("a Fri night only", (nt.gap >= 3) & (nt.dow == 4))):
            x = nt[f]
            show(sym, lab, x, "pnl", lot)
            for per, part in (("TRAIN", x[x.t0 < "2023-01-01"]), ("TEST", x[x.t0 >= "2023-01-01"])):
                if len(part) > 5:
                    print(f"R| {sym} {lab} {per}: avg % of premium kept {part.pct.mean():+.1f}% median {part.pct.median():+.1f}%"
                          f" avg pts/calendar day {(part.pnl / part.gap).mean():+.2f}", flush=True)
        # (b)(c) weeks
        W = weeks(d, ix).sort_values("t0").reset_index(drop=True)
        print(f"R| {sym} weeks {len(W)}; 20d call median {W.c20_dist.median()*100:+.1f}% put {W.p20_dist.median()*100:+.1f}%;"
              f" contango share {(W.iv <= W.iv2).mean()*100:.0f}% (iv2 known {W.iv2.notna().mean()*100:.0f}%)", flush=True)
        for lab, col in (("b ATM straddle (baseline)", "str"), ("b short 20d call", "c20"), ("b short 20d put", "p20"),
                         ("b short 20d strangle", "s20")):
            show(sym, lab, W, col, lot)
        show(sym, "c straddle, contango only", W[W.iv <= W.iv2], "str", lot)
        show(sym, "c straddle, backwardation only", W[W.iv > W.iv2], "str", lot)
        show(sym, "c strangle20, contango only", W[W.iv <= W.iv2], "s20", lot)
        show(sym, "c strangle20, backwardation", W[W.iv > W.iv2], "s20", lot)


if __name__ == "__main__":
    main()
