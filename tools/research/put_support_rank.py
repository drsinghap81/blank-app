"""Which stocks suit cash-secured puts at the next support, rolled down when broken (2 Dec 2026, Amritpal: "What are the best 10 such
stocks", after claude/covered-call-adjustments-wheel-martingale-test.md).

Data: optps-PE-YYYY branches (NSE bhavcopies 2011-2026, puts only, strikes 0.80-1.03x the near future, nearest 3 expiries) for today's
Nifty 50 + the 45 most traded F&O stocks (data/optwin_ps.csv). Same simulation as covered_call_adjust_test.sim(ver="PUTSUP"): put at the
nearest daily swing low 3-15% under the price (none -> 10% under), rolled to next month at the new support when a close breaks the
strike, never delivered; the full strike value in a liquid fund at 6.5%; fills close -1% / +1%, STT 0.1%.
Per stock (5+ years of puts): return a year, return over the liquid fund, worst fall, worst day, worst month, by period, and put
liquidity (median contracts a day in the near-month puts). Ranking chosen on 2011-2020 only, then checked on 2021-26 (top 10 vs the
rest), plus the full-period list. Prints R| lines."""
import glob
import os
import subprocess

import numpy as np
import pandas as pd
import yfinance as yf

import covered_call_adjust_test as M


def load():
    os.makedirs("ops", exist_ok=True)
    heads = subprocess.run(["git", "ls-remote", "--heads", "origin"], capture_output=True, text=True).stdout.split()
    for b in [h.replace("refs/heads/", "") for h in heads if "refs/heads/optps-" in h]:
        subprocess.run(["git", "fetch", "-q", "--depth", "1", "origin", b], check=True)
        for f in subprocess.run(["git", "ls-tree", "-r", "--name-only", "FETCH_HEAD"], capture_output=True, text=True).stdout.split():
            if f.endswith(".csv.gz"):
                open(os.path.join("ops", os.path.basename(f)), "wb").write(subprocess.run(["git", "show", f"FETCH_HEAD:{f}"], capture_output=True).stdout)
    D = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in glob.glob("ops/*.csv.gz")])
    D["SYMBOL"] = D.SYMBOL.replace({"TMPV": "TATAMOTORS", "ZOMATO": "ETERNAL"})
    D["PX"] = np.where(D.VOL.fillna(0) > 0, D.CLOSE, D.SETTLE)
    return D.drop_duplicates(["Date", "SYMBOL", "INST", "EXPIRY", "STRIKE", "TYPE"])


def stats(r, a=None, b=None):
    if a is not None:
        r = r[r.index >= a]
    if b is not None:
        r = r[r.index < b]
    if len(r) < 120:
        return None
    eq = (1 + r).cumprod(); yrs = (r.index[-1] - r.index[0]).days / 365.25
    mo = (1 + r).resample("ME").prod() - 1
    return dict(cagr=(eq.iloc[-1] ** (1 / yrs) - 1) * 100, dd=(eq / eq.cummax() - 1).min() * 100, day=r.min() * 100, mon=mo.min() * 100,
                redm=(mo < 0).mean() * 100, yrs=yrs)


def main():
    D = load()
    syms = sorted(D.SYMBOL.unique())
    print(f"R| put rows {len(D):,}; {D.Date.min().date()} .. {D.Date.max().date()}; {len(syms)} symbols", flush=True)
    Y = yf.download([s + ".NS" for s in syms if s != "TATAMOTORS"] + ["TMPV.NS", "ETERNAL.NS"], start="2010-01-01", auto_adjust=True, progress=False)["Close"]
    Y.columns = [c.replace(".NS", "") for c in Y.columns]
    if "TMPV" in Y:
        Y["TATAMOTORS"] = Y["TMPV"]
    rows = []; R = {}
    for s in syms:
        g = D[D.SYMBOL == s]
        if s not in Y.columns or g.empty:
            continue
        y = Y[s].dropna()
        try:
            res = M.sim(s, g, y, "PUTSUP")
        except Exception as ex:  # noqa: BLE001
            print(f"R| {s} error {ex}", flush=True); continue
        if not res:
            continue
        r, _ = res; R[s] = r
        pe = g[(g.INST == "OPT") & (g.TYPE == "PE")]
        nearx = pe.groupby("Date").EXPIRY.transform("min")
        liq = pe[pe.EXPIRY == nearx].groupby("Date").VOL.sum().median()
        full = stats(r); a = stats(r, None, pd.Timestamp("2021-01-01")); b = stats(r, pd.Timestamp("2021-01-01")); l2 = stats(r, r.index[-1] - pd.DateOffset(years=2))
        if full and full["yrs"] >= 5:
            rows.append(dict(sym=s, start=r.index[0].date(), **{k: round(v, 1) for k, v in full.items()}, liq=liq,
                             a_cagr=a["cagr"] if a else np.nan, a_dd=a["dd"] if a else np.nan, b_cagr=b["cagr"] if b else np.nan,
                             b_dd=b["dd"] if b else np.nan, l2=l2["cagr"] if l2 else np.nan))
    T = pd.DataFrame(rows)
    T["score"] = T.cagr / T.dd.abs().clip(lower=3)
    T["a_score"] = T.a_cagr / T.a_dd.abs().clip(lower=3)
    print(f"R| stocks with 5+ years of puts: {len(T)}", flush=True)
    print("R| ===== all, by return / worst fall (2011+ or since puts listed); returns include the 6.5% liquid fund", flush=True)
    for x in T.sort_values("score", ascending=False).itertuples():
        print(f"R|   {x.sym:11} from {x.start} | {x.cagr:+5.1f}%/yr (fund+{x.cagr - 6.5:+.1f}) worst fall {x.dd:6.1f}% worst day {x.day:5.1f}% "
              f"worst month {x.mon:5.1f}% red months {x.redm:3.0f}% | to 2020 {x.a_cagr:+5.1f}%/{x.a_dd:5.1f}% | 2021+ {x.b_cagr:+5.1f}%/{x.b_dd:5.1f}% "
              f"| last 2y {x.l2:+5.1f}% | puts/day {x.liq:,.0f}", flush=True)
    # out-of-sample: pick the 10 best by 2011-2020 (stocks with puts before 2018), hold them 2021+
    A = T[(T.start < pd.Timestamp("2018-01-01").date()) & T.a_score.notna()].sort_values("a_score", ascending=False)
    top = list(A.sym.head(10)); rest = [s for s in A.sym if s not in top]
    def book(names, a):
        P = pd.DataFrame({k: R[k][R[k].index >= a] for k in names}).fillna(0).mean(axis=1)
        return stats(P)
    for lab, a in (("2021+", pd.Timestamp("2021-01-01")), ("last 2y", max(r.index[-1] for r in R.values()) - pd.DateOffset(years=2))):
        bt, br = book(top, a), book(rest, a)
        print(f"R| out-of-sample {lab}: top 10 chosen on 2011-20 {top} -> {bt['cagr']:+.1f}%/yr worst {bt['dd']:.1f}% | the other {len(rest)} "
              f"{br['cagr']:+.1f}%/yr worst {br['dd']:.1f}%", flush=True)
    allb = book(list(T.sym), pd.Timestamp("2011-01-01"))
    print(f"R| all {len(T)} stocks together 2011+: {allb['cagr']:+.1f}%/yr worst {allb['dd']:.1f}% worst day {allb['day']:.1f}%", flush=True)


if __name__ == "__main__":
    main()
