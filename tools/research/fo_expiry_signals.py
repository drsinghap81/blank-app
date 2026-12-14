"""Edge Scout 15 Dec 2026, P1-P3: monthly stock-F&O signals measured on expiry day, point-in-time (all stocks with futures that day).
Data: NSE F&O bhavcopy on each monthly stock-futures expiry day 2010-26 (one file a month, downloaded here).
  P1 rollover: roll = OI(next + far futures) / OI(all three) at the expiry close; roll_chg vs the stock's last 3 expiries; series price change.
  P2 basis: next-month future close / spot (expiring future's settle) - 1, annualised.
  P3 PCR: put OI / call OI over the next + far monthly option series (expiring series excluded).
Trade: enter at the expiry-day close, hold to the next expiry. Futures version (next-month future close -> its final settle), 0.1% round
trip; cash version (spot -> spot), 0.4%. Equal weight, 10 names. Baselines: all F&O stocks, 10 random (3 seeds), 12-1 momentum top 10.
Moves < -45% or > +90% in one series are dropped (splits / bonuses). Train = entries before 2023; test = 2023+. Prints R| lines."""
import io
import os
import time
import zipfile

import numpy as np
import pandas as pd
import requests

S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
                  "Referer": "https://www.nseindia.com/"})
PILOT = os.environ.get("PILOT") == "1"


def get(url):
    for _ in range(3):
        try:
            r = S.get(url, timeout=60)
            if r.status_code == 200 and r.content[:2] == b"PK":
                z = zipfile.ZipFile(io.BytesIO(r.content))
                return pd.read_csv(z.open(z.namelist()[0]))
            return None
        except Exception:  # noqa: BLE001
            time.sleep(3)
    return None


def bhav(d):
    d = pd.Timestamp(d)
    if d >= pd.Timestamp("2024-07-01"):
        b = get(f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip")
        if b is not None:
            b = b[b.FinInstrmTp.isin(["STF", "STO"])]
            return pd.DataFrame({"SYMBOL": b.TckrSymb.values, "INST": np.where(b.FinInstrmTp == "STF", "FUT", "OPT"),
                                 "EXPIRY": pd.to_datetime(b.XpryDt).values, "STRIKE": b.StrkPric.values, "TYPE": b.OptnTp.values,
                                 "CLOSE": b.ClsPric.values, "SETTLE": b.SttlmPric.values, "OI": b.OpnIntrst.values,
                                 "VOL": b.TtlTradgVol.values})
    if d < pd.Timestamp("2024-07-15"):
        mon = d.strftime("%b").upper()
        b = get(f"https://archives.nseindia.com/content/historical/DERIVATIVES/{d.year}/{mon}/fo{d:%d}{mon}{d.year}bhav.csv.zip")
        if b is not None:
            b.columns = [c.strip() for c in b.columns]
            b = b[b.INSTRUMENT.isin(["FUTSTK", "OPTSTK"])]
            return pd.DataFrame({"SYMBOL": b.SYMBOL.str.strip().values, "INST": np.where(b.INSTRUMENT == "FUTSTK", "FUT", "OPT"),
                                 "EXPIRY": pd.to_datetime(b.EXPIRY_DT.str.strip(), format="%d-%b-%Y").values,
                                 "STRIKE": b.STRIKE_PR.values, "TYPE": b.OPTION_TYP.str.strip().values, "CLOSE": b.CLOSE.values,
                                 "SETTLE": b.SETTLE_PR.values, "OI": b.OPEN_INT.values, "VOL": b.CONTRACTS.values})
    return None


def snapshots():
    start = pd.Timestamp("2021-01-04" if PILOT else "2010-01-04")
    stop = pd.Timestamp("2022-07-01") if PILOT else pd.Timestamp.today()
    d, b = start, None
    while b is None and d < start + pd.Timedelta(days=15):
        b = bhav(d); d += pd.offsets.BDay(1)
    E = b[b.INST == "FUT"].EXPIRY.min()
    snaps = []
    while E < stop:
        b = None
        for cand in (E, E - pd.offsets.BDay(1), E - pd.offsets.BDay(2), E - pd.offsets.BDay(3), E + pd.offsets.BDay(1)):
            b = bhav(cand)
            if b is not None:
                break
        if b is None:
            print(f"R| missing bhavcopy {E.date()} (and neighbours)", flush=True); break
        fut = b[b.INST == "FUT"]
        ex = sorted(fut.EXPIRY.unique())
        ex = [pd.Timestamp(x) for x in ex]
        if cand != E and ex[0] != E:
            print(f"R| expiry {E.date()} file from {cand.date()}, near expiry {ex[0].date()}", flush=True)
            E = ex[0] if ex[0] <= cand + pd.Timedelta(days=1) else E
            if ex[0] != E:
                E = [x for x in ex if x > cand][0] if any(x > cand for x in ex) else E + pd.Timedelta(days=30); continue
        if ex[0] != E or len(ex) < 2:
            print(f"R| odd expiry list at {E.date()}: {[x.date() for x in ex[:3]]}", flush=True)
            E = [x for x in ex if x > E][0] if any(x > E for x in ex) else E + pd.Timedelta(days=30); continue
        E2 = ex[1]; E3 = ex[2] if len(ex) > 2 else None
        f = fut.pivot_table(index="SYMBOL", columns="EXPIRY", values=["CLOSE", "SETTLE", "OI", "VOL"], aggfunc="last")
        o = b[(b.INST == "OPT") & (b.EXPIRY > E)]
        po = o.groupby(["SYMBOL", "TYPE"]).OI.sum().unstack()
        sn = pd.DataFrame(index=f.index)
        sn["spot"] = f[("SETTLE", E)]
        nc = f[("CLOSE", E2)].where(f[("VOL", E2)].fillna(0) > 0, f[("SETTLE", E2)])
        sn["nclose"] = nc
        sn["oi1"] = f[("OI", E)].fillna(0); sn["oi2"] = f[("OI", E2)].fillna(0)
        sn["oi3"] = f[("OI", E3)].fillna(0) if E3 is not None and ("OI", E3) in f.columns else 0.0
        sn["put"] = po.get("PE"); sn["call"] = po.get("CE")
        sn["E"] = E; sn["E2"] = E2
        snaps.append(sn.reset_index())
        print(f"R| snap {E.date()} stocks {len(sn)}", flush=True) if len(snaps) % 24 == 1 else None
        E = E2
    return pd.concat(snaps, ignore_index=True)


def stats(r, dates):
    if len(r) < 6:
        return dict(cagr=np.nan, dd=np.nan, rdd=np.nan, n=len(r))
    eq = np.cumprod(1 + np.asarray(r))
    yrs = max((dates[-1] - dates[0]).days / 365.25 + 1 / 12, 0.25)
    cagr = (eq[-1] ** (1 / yrs) - 1) * 100
    dd = (eq / np.maximum.accumulate(np.r_[1, eq])[1:] - 1).min() * 100
    return dict(cagr=cagr, dd=dd, rdd=cagr / abs(dd) if dd < 0 else np.nan, n=len(r))


def main():
    A = snapshots()
    A = A.sort_values(["SYMBOL", "E"]).reset_index(drop=True)
    print(f"R| snapshots {A.E.nunique()} expiries {A.E.min().date()}..{A.E.max().date()}; rows {len(A):,}; symbols {A.SYMBOL.nunique()}", flush=True)
    # next-series outcome: spot at the next expiry for the same symbol
    A["k"] = A.E.rank(method="dense").astype(int)
    nxt = A[["SYMBOL", "k", "spot"]].rename(columns={"spot": "spot_next"}).assign(k=lambda x: x.k - 1)
    A = A.merge(nxt, on=["SYMBOL", "k"], how="left")
    A["r_fut"] = A.spot_next / A.nclose - 1
    A["r_cash"] = A.spot_next / A.spot - 1
    bad = (A.r_cash < -0.45) | (A.r_cash > 0.9) | (A.r_fut < -0.45) | (A.r_fut > 0.9)
    print(f"R| dropped split-like moves: {int(bad.sum())} of {int(A.r_cash.notna().sum())}", flush=True)
    A.loc[bad, ["r_fut", "r_cash"]] = np.nan
    g = A.groupby("SYMBOL")
    A["prev_r"] = g.r_cash.shift(1)  # return over the series that just ended (known at E)
    A["roll"] = (A.oi2 + A.oi3) / (A.oi1 + A.oi2 + A.oi3).replace(0, np.nan)
    A["roll_avg3"] = g.roll.transform(lambda s: s.shift(1).rolling(3, min_periods=3).mean())
    A["roll_chg"] = A.roll - A.roll_avg3
    days = (A.E2 - A.E).dt.days.clip(lower=1)
    A["basis"] = (A.nclose / A.spot - 1) * 365 / days * 100
    A["pcr"] = A.put / A.call.replace(0, np.nan)
    A["pcr_chg"] = A.pcr - g.pcr.shift(1)
    A["optoi"] = A.put.fillna(0) + A.call.fillna(0)
    lr = np.log1p(A.r_cash)
    # 12-1 momentum from series returns known at E: series k-12 .. k-2 (skip the last)
    A["mom"] = g.prev_r.transform(lambda s: np.log1p(s).shift(1).rolling(11, min_periods=11).sum())
    del lr
    A = A[A.r_fut.notna() & A.r_cash.notna() & (A.nclose > 0) & (A.spot > 0) & (A.oi2 > 0)].copy()
    dates = sorted(A.E.unique())
    last = pd.Timestamp(dates[-1]); TEST = pd.Timestamp("2023-01-01"); L12 = last - pd.Timedelta(days=365)
    print(f"R| usable trades {len(A):,} over {len(dates)} series; last entry {last.date()}", flush=True)

    def pick(name, fn):
        out = {}
        for E, x in A.groupby("E"):
            s = fn(x)
            if s is not None and len(s):
                out[E] = s
        return out

    def topn(col, n=10, asc=False, cond=None):
        def f(x):
            y = x if cond is None else x[cond(x)]
            y = y[y[col].notna()]
            if len(y) < n:
                return None
            return y.sort_values(col, ascending=asc).head(n)
        return f

    def quint(col, q, cond=None):
        def f(x):
            y = x if cond is None else x[cond(x)]
            y = y[y[col].notna()]
            if len(y) < 25:
                return None
            k = pd.qcut(y[col].rank(method="first"), 5, labels=False)
            return y[k == q]
        return f

    liq = lambda x: x.optoi >= x.optoi.quantile(0.2)  # noqa: E731
    V = {
        "ALL F&O stocks": lambda x: x,
        "MOM 12-1 top10": topn("mom"),
        "P1 roll_chg top10 | price up": topn("roll_chg", cond=lambda x: x.prev_r > 0),
        "P1 roll_chg top10": topn("roll_chg"),
        "P1 roll_chg bottom10": topn("roll_chg", asc=True),
        "P1 roll% top10 | price up": topn("roll", cond=lambda x: x.prev_r > 0),
        "P1 lore Q5 roll & price down": quint("roll", 4, cond=lambda x: x.prev_r < 0),
        "P1 lore Q5 roll & price up": quint("roll", 4, cond=lambda x: x.prev_r > 0),
        "P2 basis top10": topn("basis"),
        "P2 basis bottom10": topn("basis", asc=True),
        "P2 basis top10 | basis>0": topn("basis", cond=lambda x: x.basis > 0),
        "P3 pcr top10 (liquid)": topn("pcr", cond=liq),
        "P3 pcr bottom10 (liquid)": topn("pcr", asc=True, cond=liq),
        "P3 pcr_chg top10 (liquid)": topn("pcr_chg", cond=liq),
    }
    for q in range(5):
        V[f"P1 roll_chg Q{q + 1}"] = quint("roll_chg", q)
        V[f"P2 basis Q{q + 1}"] = quint("basis", q)
        V[f"P3 pcr Q{q + 1} (liquid)"] = quint("pcr", q, cond=liq)
    rng = np.random.default_rng
    for seed in (1, 2, 3):
        R = rng(seed)
        V[f"RANDOM10 seed{seed}"] = (lambda R: (lambda x: x.iloc[R.choice(len(x), 10, replace=False)] if len(x) >= 10 else None))(R)

    series = {}
    for name, fn in V.items():
        P = pick(name, fn)
        for ver, col, cost in (("fut", "r_fut", 0.001), ("cash", "r_cash", 0.004)):
            r = pd.Series({E: s[col].mean() - cost for E, s in P.items()}).sort_index()
            series[(name, ver)] = r
            idx = list(r.index)
            tr = r[r.index < TEST]; te = r[r.index >= TEST]; l12 = r[r.index >= L12]
            a = stats(tr.values, list(tr.index)); b = stats(te.values, list(te.index)); c = stats(l12.values, list(l12.index))
            per = r.mean() * 100
            yrs = r.groupby(pd.DatetimeIndex(r.index).year).apply(lambda s: (np.prod(1 + s) - 1) * 100)
            ys = " ".join(f"{y}:{v:+.0f}" for y, v in sorted(yrs.items(), reverse=True))
            print(f"R| {name:32s} {ver:4s} series {len(idx)} avg/series {per:+.2f}% | TRAIN cagr {a['cagr']:+.1f} dd {a['dd']:.1f} r/dd {a['rdd']:.2f}"
                  f" | TEST cagr {b['cagr']:+.1f} dd {b['dd']:.1f} r/dd {b['rdd']:.2f} | L12 {((np.prod(1 + l12.values) - 1) * 100) if len(l12) else np.nan:+.1f}%"
                  f" | {ys}", flush=True)
    mom = series[("MOM 12-1 top10", "fut")]
    for (name, ver), r in series.items():
        if ver == "fut" and name.startswith("P") and "Q" not in name:
            j = pd.concat([r, mom], axis=1).dropna()
            allr = pd.concat([r, series[("ALL F&O stocks", "fut")]], axis=1).dropna()
            print(f"R| corr {name}: with momentum {j.corr().iloc[0, 1]:.2f}; with all-stocks {allr.corr().iloc[0, 1]:.2f}", flush=True)
    # losing runs for top10 variants (series)
    for (name, ver), r in series.items():
        if ver == "fut" and "top10" in name:
            neg = (r < 0).astype(int).values; run = best = 0
            for v in neg:
                run = run + 1 if v else 0; best = max(best, run)
            print(f"R| worst losing run (series) {name}: {best}; win% {(r > 0).mean() * 100:.0f}", flush=True)


if __name__ == "__main__":
    main()
