"""Edge Scout 15 Dec 2026, P4: weekly short straddle / iron fly only when implied vol > realized vol (Sinclair's rule; variance premium).
Data: opt-* branches (NIFTY / BANKNIFTY options, nearest 3 expiries, strikes +-12%, EOD bhavcopy); index closes from Yahoo.
Entry: close of the first session after the previous expiry, next weekly expiry (<= 8 calendar days), ATM = strike with smallest |CE-PE|.
Held to expiry, settled at intrinsic on the index close. Costs: 0.5 pt + 0.5% of premium per leg at entry; 0.5 pt + 0.125% of intrinsic
for legs settling in the money. Points per unit; Rs at today's lots (Nifty 65, Bank Nifty 30). Prints R| lines."""
import glob
import os
import subprocess

import numpy as np
import pandas as pd
import yfinance as yf

LOT = {"NIFTY": 65, "BANKNIFTY": 30}
YH = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK"}
PILOT = os.environ.get("PILOT") == "1"


def load():
    os.makedirs("optd_", exist_ok=True)
    heads = subprocess.run(["git", "ls-remote", "--heads", "origin"], capture_output=True, text=True).stdout.split()
    brs = sorted(h.replace("refs/heads/", "") for h in heads if h.startswith("refs/heads/opt-"))
    if PILOT:
        brs = [b for b in brs if b >= "opt-2020"][:2]
    for b in brs:
        subprocess.run(["git", "fetch", "-q", "--depth", "1", "origin", b], check=True)
        for f in subprocess.run(["git", "ls-tree", "-r", "--name-only", "FETCH_HEAD", "opt"], capture_output=True, text=True).stdout.split():
            if f.endswith(".csv.gz"):
                open(os.path.join("optd_", os.path.basename(f)), "wb").write(subprocess.run(["git", "show", f"FETCH_HEAD:{f}"], capture_output=True).stdout)
    D = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in glob.glob("optd_/*.csv.gz")])
    D = D[D.INST == "OPT"].drop_duplicates(["Date", "SYMBOL", "EXPIRY", "STRIKE", "TYPE"])
    D["PX"] = np.where(D.VOL.fillna(0) > 0, D.CLOSE, D.SETTLE)
    return D


def weeks(D, sym, ix):
    d = D[D.SYMBOL == sym]
    exps = sorted(d.EXPIRY.unique())
    dates = np.array(sorted(d.Date.unique()))
    rows = []
    rv = np.log(ix).diff()
    rv20 = rv.rolling(20).std() * np.sqrt(252); rv10 = rv.rolling(10).std() * np.sqrt(252)
    for i in range(1, len(exps)):
        E0, E = pd.Timestamp(exps[i - 1]), pd.Timestamp(exps[i])
        nx = dates[dates > np.datetime64(E0)]
        if not len(nx):
            continue
        t0 = pd.Timestamp(nx[0]); T = (E - t0).days
        if T < 1 or T > 8 or t0 >= E:
            continue
        x = d[(d.Date == t0) & (d.EXPIRY == E)]
        ce = x[x.TYPE == "CE"].set_index("STRIKE").PX; pe = x[x.TYPE == "PE"].set_index("STRIKE").PX
        k = ce.index.intersection(pe.index)
        if len(k) < 5 or t0 not in ix.index or E not in ix.index:
            continue
        diff = (ce[k] - pe[k]).abs()
        K = float(diff.idxmin()); c, p = float(ce[K]), float(pe[K])
        S0, SE = float(ix[t0]), float(ix[E])
        st = c + p
        iv = st / (S0 * 0.8 * np.sqrt(T / 365))
        cost_in = lambda v: 0.5 + 0.005 * v  # noqa: E731
        cost_out = lambda v: (0.5 + 0.00125 * v) if v > 0 else 0.0  # noqa: E731
        ic, ip = max(SE - K, 0), max(K - SE, 0)
        pnl_str = st - ic - ip - cost_in(c) - cost_in(p) - cost_out(ic) - cost_out(ip)
        row = dict(sym=sym, t0=t0, E=E, T=T, K=K, S0=S0, SE=SE, credit=st, iv=iv, rv20=rv20.get(t0, np.nan), rv10=rv10.get(t0, np.nan),
                   str_pnl=pnl_str, str_cap=0.12 * K)
        for w in (0.02, 0.03):
            kc = ce.index[np.argmin(np.abs(ce.index - K * (1 + w)))]; kp = pe.index[np.argmin(np.abs(pe.index - K * (1 - w)))]
            if kc <= K or kp >= K:
                row[f"fly{int(w*100)}_pnl"] = np.nan; continue
            wc, wp = float(ce[kc]), float(pe[kp])
            lc, lp = max(SE - kc, 0), max(kp - SE, 0)
            pnl = pnl_str - wc - wp - cost_in(wc) - cost_in(wp) + lc + lp - cost_out(lc) - cost_out(lp)
            width = max(kc - K, K - kp)
            cap = width - (st - wc - wp)
            row[f"fly{int(w*100)}_pnl"] = pnl; row[f"fly{int(w*100)}_cap"] = max(cap, 1.0)
        rows.append(row)
    return pd.DataFrame(rows)


def summ(x, col, cap, lot):
    if len(x) < 5:
        return None
    p = x[col].dropna()
    if len(p) < 5:
        return None
    rs = p * lot
    yrs = max((x.E.max() - x.E.min()).days / 365.25, 0.25)
    cum = rs.cumsum(); dd = (cum - np.maximum.accumulate(np.r_[0, cum.values])[1:]).min()
    peryr = rs.sum() / yrs
    capv = (x.loc[p.index, cap] * lot).median()
    neg = (p < 0).astype(int).values; run = best = 0
    for v in neg:
        run = run + 1 if v else 0; best = max(best, run)
    return dict(n=len(p), win=(p > 0).mean() * 100, avg=p.mean(), worst=p.min() * lot, peryr=peryr, dd=dd,
                rdd=peryr / abs(dd) if dd < 0 else np.nan, pct=peryr / capv * 100, run=best)


def main():
    D = load()
    print(f"R| option rows {len(D):,} {D.Date.min().date()}..{D.Date.max().date()}", flush=True)
    for sym in ("NIFTY", "BANKNIFTY"):
        ix = yf.download(YH[sym], start="2009-01-01", auto_adjust=False, progress=False)["Close"].squeeze().dropna()
        ix.index = pd.to_datetime(ix.index).tz_localize(None)
        W = weeks(D, sym, ix)
        if W.empty:
            print(f"R| {sym}: no weeks", flush=True); continue
        if sym == "NIFTY":
            W = W[W.t0 >= "2019-02-01"]
        else:
            W = W[(W.t0 >= "2016-06-01") & (W.t0 <= "2024-11-30")]
        W = W.sort_values("t0").reset_index(drop=True)
        W["ratio20"] = W.iv / W.rv20; W["ratio10"] = W.iv / W.rv10
        print(f"R| {sym}: weeks {len(W)} {W.t0.min().date()}..{W.t0.max().date()}; median IV {W.iv.median()*100:.1f}% RV20 {W.rv20.median()*100:.1f}%"
              f" IV/RV20 median {W.ratio20.median():.2f}, share >=1 {(W.ratio20 >= 1).mean()*100:.0f}%", flush=True)
        F = {"every week": lambda w: w, "IV/RV20>=1.0": lambda w: w[w.ratio20 >= 1.0], "IV/RV20>=1.2": lambda w: w[w.ratio20 >= 1.2],
             "IV/RV10>=1.0": lambda w: w[w.ratio10 >= 1.0], "IV/RV20<1.0 (opposite)": lambda w: w[w.ratio20 < 1.0]}
        last = W.E.max(); L12 = last - pd.Timedelta(days=365)
        for st, col, cap in (("straddle", "str_pnl", "str_cap"), ("fly 2%", "fly2_pnl", "fly2_cap"), ("fly 3%", "fly3_pnl", "fly3_cap")):
            for fn, f in F.items():
                w = f(W)
                out = []
                for lab, part in (("TRAIN", w[w.t0 < "2023-01-01"]), ("TEST", w[w.t0 >= "2023-01-01"]), ("L12", w[w.t0 >= L12])):
                    s = summ(part, col, cap, LOT[sym])
                    out.append(f"{lab} " + ("n/a" if s is None else
                               f"n {s['n']} win {s['win']:.0f}% avg {s['avg']:+.1f}pt Rs/yr {s['peryr']/1e3:+.0f}k worst {s['worst']/1e3:+.0f}k "
                               f"dd {s['dd']/1e3:+.0f}k r/dd {s['rdd']:.2f} %cap/yr {s['pct']:+.0f} run {s['run']}"))
                yr = w.groupby(w.t0.dt.year)[col].sum() * LOT[sym] / 1e3
                ys = " ".join(f"{y}:{v:+.0f}k" for y, v in sorted(yr.items(), reverse=True))
                print(f"R| {sym} {st:8s} {fn:22s} | " + " | ".join(out) + f" | {ys}", flush=True)


if __name__ == "__main__":
    main()
