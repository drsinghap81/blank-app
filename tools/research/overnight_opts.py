"""Edge Scout 19 Dec 2026, P2-P4 (Amritpal's request R3): overnight (BTST / STBT) and weekly option setups on Nifty / Bank Nifty
weeklies, from published ideas. NSE F&O bhavcopy (opt-* branches, OPEN and CLOSE), index OHLC from Yahoo.
P2 Short ATM straddle sold at the close, bought back at the next session's OPEN (Bhat, Pandey & Rao 2024; Muravyev & Ni 2020),
   vs the same straddle open -> close the same day and close -> close.
P3 BTST: buy the ATM call (put) at a strong (weak) close, sell at the next open / close.
P4 Weekly: after a 5-session move sell the OTM option on the side the index moved away from, held to expiry.
Costs per leg per side: 0.5 pt + 0.5% of premium + Rs 20 an order; STT 0.1% of premium on sales. P4 expiry: 0.5 pt + 0.125% of
intrinsic when in the money. A night is skipped when a leg did not trade on either day. Rs per lot (65 / 30). Prints R| lines."""
import subprocess
import time

import numpy as np
import pandas as pd
import yfinance as yf

from vrp_weekly import LOT, YH, load

T23 = pd.Timestamp("2023-01-01")


def ohlc(sym):
    x = yf.download(YH[sym], start="2015-01-01", auto_adjust=False, progress=False)
    if isinstance(x.columns, pd.MultiIndex):
        x.columns = x.columns.get_level_values(0)
    x.index = pd.to_datetime(x.index).tz_localize(None)
    return x[["Open", "High", "Low", "Close"]].dropna()


def show(lab, w, col, lot, pct=None):
    w = w.dropna(subset=[col]).sort_values("t"); out = []
    if not len(w):
        print(f"R| {lab}: none"); return {}
    last = w.t.max(); res = {}
    for nm, p in (("TRAIN", w[w.t < T23]), ("TEST", w[w.t >= T23]), ("L12", w[w.t >= last - pd.Timedelta(days=365)])):
        if len(p) < 5:
            out.append(f"{nm} n {len(p)}"); continue
        rs = p[col] * lot; cum = rs.cumsum().to_numpy(); dd = (cum - np.maximum.accumulate(np.r_[0, cum])[1:]).min()
        yrs = max((p.t.max() - p.t.min()).days / 365.25, 0.25); run = mx = 0
        for v in rs:
            run = run + 1 if v < 0 else 0; mx = max(mx, run)
        a = rs.sum() / yrs; t = p[col].mean() / (p[col].std() / np.sqrt(len(p))); res[nm] = a / abs(dd) if dd < 0 else 9
        out.append(f"{nm} n {len(p)} win {(rs > 0).mean() * 100:.0f}% avg {p[col].mean():+.2f}pt (t {t:+.1f})" + (f" {(p[col] / p[pct]).mean() * 100:+.1f}%prem" if pct else "")
                   + f" Rs/yr {a / 1e3:+.0f}k %cap/yr {a / (p.cap.mean() * lot) * 100:+.0f} worst {rs.min() / 1e3:+.0f}k dd {dd / 1e3:+.0f}k r/dd {res[nm]:.2f} run {mx}")
    ys = " ".join(f"{y}:{v:+.0f}k" for y, v in sorted((w.groupby(w.t.dt.year)[col].sum() * lot / 1e3).items(), reverse=True))
    print(f"R| {lab:44s} | " + " | ".join(out) + f" | {ys}", flush=True)
    return res


def nights(d, X, sym):
    lot = LOT[sym]; od = 20 / lot
    buy = lambda v: 0.5 + 0.005 * v + od; sell = lambda v: buy(v) + 0.001 * v  # noqa: E731
    rows = []; G = {k: g.set_index(["EXPIRY", "STRIKE", "TYPE"]).sort_index() for k, g in d.groupby("Date")}
    dates = [t for t in sorted(G) if t in X.index]
    for t, t1 in zip(dates[:-1], dates[1:]):
        g0, g1 = G[t], G[t1]
        gap = (t1 - t).days
        if gap > 6:
            continue
        exps = sorted(e for e in set(g0.index.get_level_values(0)) if e > t1)
        x = X.loc[t]; px = X.Close[X.index < t]
        if not len(px):
            continue
        ret = x.Close / px.iloc[-1] - 1; rngp = (x.Close - x.Low) / max(x.High - x.Low, 1e-9)
        for k, E in enumerate(exps[:2]):
            if (E - t).days > 10 + 7 * k:
                continue
            a = g0.loc[E]; tr = a[a.VOL > 0].CLOSE.unstack("TYPE")
            if "CE" not in tr or "PE" not in tr:
                continue
            tr = tr.dropna()
            if len(tr) < 5:
                continue
            K = (tr.CE - tr.PE).abs().idxmin(); c0, p0 = float(tr.CE[K]), float(tr.PE[K])
            try:
                c, p = g1.loc[(E, K, "CE")], g1.loc[(E, K, "PE")]
            except KeyError:
                continue
            if not (c.VOL > 0 and p.VOL > 0 and c.OPEN > 0 and p.OPEN > 0):
                continue
            s0 = c0 + p0
            row = dict(t=t, t1=t1, gap=gap, k=k, K=K, cap=0.12 * K, prem=s0, dte=(E - t).days, ret=ret, rp=rngp, c0=c0, p0=p0,
                       night_g=s0 - c.OPEN - p.OPEN, cc_g=s0 - c.CLOSE - p.CLOSE)
            row["night"] = row["night_g"] - sell(c0) - sell(p0) - buy(c.OPEN) - buy(p.OPEN)
            row["cc"] = row["cc_g"] - sell(c0) - sell(p0) - buy(c.CLOSE) - buy(p.CLOSE)
            row["day_g"] = c.OPEN + p.OPEN - c.CLOSE - p.CLOSE                       # same contract, next day's session
            row["day"] = row["day_g"] - sell(c.OPEN) - sell(p.OPEN) - buy(c.CLOSE) - buy(p.CLOSE)
            for nm, q0, q in (("C", c0, c), ("P", p0, p)):                           # long single options (P3)
                row[f"{nm}_open"] = q.OPEN - q0 - buy(q0) - sell(q.OPEN); row[f"{nm}_close"] = q.CLOSE - q0 - buy(q0) - sell(q.CLOSE)
            rows.append(row)
    return pd.DataFrame(rows)


def weekly(d, X, sym):
    lot = LOT[sym]; od = 20 / lot; rows = []
    inn = lambda v: 0.5 + 0.006 * v + od; out = lambda v: 0.5 + 0.00125 * v if v > 0 else 0.0  # noqa: E731
    exps = sorted(d.EXPIRY.unique()); dates = np.array(sorted(d.Date.unique())); r5 = X.Close / X.Close.shift(5) - 1
    for i in range(1, len(exps)):
        E0, E = pd.Timestamp(exps[i - 1]), pd.Timestamp(exps[i]); nx = dates[dates > np.datetime64(E0)]
        if not len(nx):
            continue
        t = pd.Timestamp(nx[0]); T = (E - t).days
        if T < 1 or T > 8 or t not in X.index or E not in X.index:
            continue
        S, SE = X.Close[t], X.Close[E]; a = d[(d.Date == t) & (d.EXPIRY == E) & (d.VOL > 0)]; row = dict(t=t, r5=r5[t], cap=0.12 * S)
        for D in (1.5, 2.5):
            for ty, sg in (("C", 1), ("P", -1)):
                q = a[a.TYPE == ty + "E"]; tgt = S * (1 + sg * D / 100)
                if not len(q):
                    continue
                z = q.iloc[(q.STRIKE - tgt).abs().argmin()]
                if abs(z.STRIKE / tgt - 1) > 0.006:
                    continue
                it = max(sg * (SE - z.STRIKE), 0); row[f"{ty}{D}"] = z.CLOSE - it - inn(z.CLOSE) - out(it)
            if f"C{D}" in row and f"P{D}" in row:
                row[f"S{D}"] = row[f"C{D}"] + row[f"P{D}"]
        rows.append(row)
    return pd.DataFrame(rows)


def load_retry():
    for k in range(6):                                                           # GitHub fetches failed at random on 19 Dec 2026
        try:
            return load()
        except subprocess.CalledProcessError:
            print("R| branch fetch failed, retry", k + 1, flush=True); time.sleep(20)
    return load()


def main():
    D = load_retry()
    print(f"R| option rows {len(D):,} {D.Date.min().date()}..{D.Date.max().date()}", flush=True)
    for sym in ("NIFTY", "BANKNIFTY"):
        X = ohlc(sym); d = D[D.SYMBOL == sym]; lot = LOT[sym]
        d = d[d.Date >= "2019-02-01"] if sym == "NIFTY" else d[(d.Date >= "2016-06-01") & (d.Date <= "2024-11-30")]
        N = nights(d, X, sym)
        print(f"R| {sym} nights {len(N)}; premium median {N.prem.median():.0f}", flush=True)
        for k in (0, 1):
            for lab, f in (("all nights", N.gap > 0), ("one-day nights", N.gap == 1)):
                w = N[(N.k == k) & f]
                for col in ("night", "night_g", "day", "day_g", "cc", "cc_g"):
                    if col in ("night", "night_g") or lab == "all nights":
                        show(f"{sym} P2 exp{k + 1} {lab} {col}", w, col, lot, "prem")
        n0 = N[N.k == 0]
        for dt in range(1, 8):
            z = n0[n0.dte == dt]
            if len(z) > 30:
                print(f"R| {sym} P2 INFO dte {dt}: n {len(z)} night gross {z.night_g.mean():+.2f} net {z.night.mean():+.2f} day gross {z.day_g.mean():+.2f}", flush=True)
        for M in (0.5, 1.0):
            up = (n0.rp >= 0.8) & (n0.ret >= M / 100); dn = (n0.rp <= 0.2) & (n0.ret <= -M / 100)
            for ex in ("open", "close"):
                for lab, a, b in (("with", "C", "P"), ("OPPOSITE", "P", "C")):
                    w = pd.concat([n0[up].assign(v=n0[f"{a}_{ex}"], pr=n0[f"{a.lower()}0"]), n0[dn].assign(v=n0[f"{b}_{ex}"], pr=n0[f"{b.lower()}0"])])
                    w["cap"] = w.pr; show(f"{sym} P3 M{M} sell {ex} {lab}", w, "v", lot, "pr")
        for ex in ("open", "close"):
            for a in "CP":
                show(f"{sym} P3 every day {a} sell {ex}", n0.assign(pr=n0[f"{a.lower()}0"], cap=n0[f"{a.lower()}0"]), f"{a}_{ex}", lot, "pr")
        W = weekly(d, X, sym)
        print(f"R| {sym} weeks {len(W)}", flush=True)
        for Dd in (1.5, 2.5):
            for M in (0.5, 1.5):
                up, dn = W.r5 >= M / 100, W.r5 <= -M / 100
                for lab, a, b in (("away side", "P", "C"), ("OPPOSITE side", "C", "P")):
                    show(f"{sym} P4 M{M} D{Dd} {lab}", pd.concat([W[up].assign(v=W[f"{a}{Dd}"]), W[dn].assign(v=W[f"{b}{Dd}"])]), "v", lot)
            show(f"{sym} P4 strangle every week D{Dd}", W, f"S{Dd}", lot)


if __name__ == "__main__":
    main()
