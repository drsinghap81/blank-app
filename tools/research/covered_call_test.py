"""Covered calls on top Indian large caps, plus a put sold when the stock falls to the call-reduced cost (2 Dec 2026, Amritpal:
"If I do a covered call on blue chip liquid stock ... stock at 1000, call on first day of month at 30 -> cost 970. If it comes to 970
I short a put of 30 and then breakeven at 940 and keep on repeating. Check for stocks like reliance hdfc icici tata steel tata motor,
top 10 large caps").

Data: NSE F&O bhavcopies 2011-2026 (branches optcc-CE-YYYY / optcc-PE-YYYY via .github/workflows/fetch-optcc.yml): monthly stock options,
strikes 0.85-1.15 x the near future, nearest 3 expiries, plus the near futures. Stock returns from Yahoo (adjusted: dividends in).
Names: RELIANCE HDFCBANK ICICIBANK TCS INFY BHARTIARTL ITC LT SBIN KOTAKBANK TATASTEEL TATAMOTORS (TMPV after the Oct 2025 demerger).

Each month (first trading day = entry, F0 = near-month future close):
  HOLD   own the stock (buy and hold, the benchmark)
  CC     own the stock + sell 1 call of this month's expiry at that close: strike ATM (nearest F0) / 2% OTM / 5% OTM; held to expiry
         (ITM at expiry = the stock is called away at the strike; modelled as paying max(0, F_T - K) and keeping the stock)
  CC+P   CC, and on the first close before expiry (2+ sessions left) at or below F0 - call premium (the "effective cost"), sell 1 ATM put
         of the same expiry at that close; held to expiry (ITM = buy a 2nd unit at the strike; modelled as paying max(0, K - F_T))
  filter: "uptrend" versions write only while the stock closes above its 200-day average at the entry.
Option fill = close (settle if no trades) minus 1% (selling at the bid), STT 0.1% of premium; ITM at expiry costs 0.2% of the stock
(physical delivery STT + re-buy). A month whose futures move disagrees with Yahoo by >15% (split / bonus / demerger) has no option leg.
Results per 1 unit of stock (option P&L / F0 added to the stock's month return). CC+P needs cash for the put: the ACCOUNT version keeps
2x the stock value - half in the stock, half in a liquid fund at 6.5% a year that secures the put - so its return is on 2x capital.
Periods: last 2y, 2019+, 2011+. Prints R| lines."""
import glob
import os
import subprocess

import numpy as np
import pandas as pd
import yfinance as yf

NAMES = ["RELIANCE", "HDFCBANK", "ICICIBANK", "TCS", "INFY", "BHARTIARTL", "ITC", "LT", "SBIN", "KOTAKBANK", "TATASTEEL", "TATAMOTORS"]
SLIP, STT, ITM_COST, LIQ = 0.01, 0.001, 0.002, 0.065


def load():
    os.makedirs("occ", exist_ok=True)
    heads = subprocess.run(["git", "ls-remote", "--heads", "origin"], capture_output=True, text=True).stdout.split()
    for b in [h.replace("refs/heads/", "") for h in heads if "refs/heads/optcc-" in h]:
        subprocess.run(["git", "fetch", "-q", "--depth", "1", "origin", b], check=True)
        for f in subprocess.run(["git", "ls-tree", "-r", "--name-only", "FETCH_HEAD"], capture_output=True, text=True).stdout.split():
            if f.endswith(".csv.gz"):
                open(os.path.join("occ", os.path.basename(f)), "wb").write(subprocess.run(["git", "show", f"FETCH_HEAD:{f}"], capture_output=True).stdout)
    D = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in glob.glob("occ/*.csv.gz")])
    D["SYMBOL"] = D.SYMBOL.replace({"TMPV": "TATAMOTORS"})
    D["PX"] = np.where(D.VOL.fillna(0) > 0, D.CLOSE, D.SETTLE)
    return D.drop_duplicates(["Date", "SYMBOL", "INST", "EXPIRY", "STRIKE", "TYPE"])


def main():
    D = load()
    print(f"R| option rows {len(D):,}; {D.Date.min().date()} .. {D.Date.max().date()}; types {sorted(D.TYPE.dropna().unique())}", flush=True)
    Y = yf.download([n + ".NS" for n in NAMES] + ["TMPV.NS"], start="2010-01-01", auto_adjust=True, progress=False)["Close"]
    Y.columns = [c.replace(".NS", "") for c in Y.columns]
    if "TMPV" in Y.columns:                                    # Tata Motors before + Tata Motors Passenger after the demerger
        Y["TATAMOTORS"] = Y["TATAMOTORS"].combine_first(Y["TMPV"]) if "TATAMOTORS" in Y.columns else Y["TMPV"]
    rows = []
    for nm in NAMES:
        g = D[D.SYMBOL == nm]
        if g.empty or nm not in Y.columns:
            print(f"R| {nm}: no data", flush=True); continue
        fut = g[g.INST == "FUT"].sort_values(["Date", "EXPIRY"])
        near = fut.groupby("Date").first()                      # near-month future per day
        days = near.index
        y = Y[nm].dropna(); s200 = y.rolling(200).mean()
        opt = g[g.INST == "OPT"]
        CE = {k: v for k, v in opt[opt.TYPE == "CE"].groupby(["Date", "EXPIRY"])}
        PE = {k: v for k, v in opt[opt.TYPE == "PE"].groupby(["Date", "EXPIRY"])}
        firsts = list(pd.Series(days, index=days).groupby(days.to_period("M")).first())
        for i, d0 in enumerate(firsts[:-1]):
            d1 = firsts[i + 1]
            if d0 not in y.index or d1 not in y.index:
                continue
            sret = y.loc[d1] / y.loc[d0] - 1                    # stock month return (dividends in)
            E = near.loc[d0, "EXPIRY"]; F0 = float(near.loc[d0, "CLOSE"])
            ft = fut[(fut.EXPIRY == E) & (fut.Date <= E)]
            if ft.empty or ft.Date.max() < E - pd.Timedelta(days=3):
                continue
            FT = float(ft.CLOSE.iloc[-1])
            yE = y[y.index <= E]
            ok = len(yE) and abs((FT / F0) - (yE.iloc[-1] / y.loc[d0])) < 0.15
            up = bool(y.loc[d0] > s200.loc[d0]) if np.isfinite(s200.loc[d0]) else None
            r = dict(sym=nm, d=d0, sret=sret, up=up, ok=bool(ok))
            c = CE.get((d0, E))
            for lab, m in (("atm", 1.0), ("o2", 1.02), ("o5", 1.05)):
                r[f"cc_{lab}"] = np.nan
                if not ok or c is None:
                    continue
                cc = c[c.PX > 0]
                cc = cc[cc.STRIKE >= F0 * m * (0.995 if m > 1 else 0)] if m > 1 else cc
                if cc.empty:
                    continue
                k = cc.iloc[(cc.STRIKE - F0 * m).abs().argsort()[:1]] if m == 1 else cc.sort_values("STRIKE").head(1)
                K, P = float(k.STRIKE.iloc[0]), float(k.PX.iloc[0])
                pay = max(0.0, FT - K)
                net = P * (1 - SLIP - STT) - pay - (ITM_COST * FT if pay > 0 else 0)
                r[f"cc_{lab}"] = net / F0; r[f"prem_{lab}"] = P / F0; r[f"called_{lab}"] = pay > 0
                # the put on the dip (to the call-reduced cost) - same expiry, ATM at that close
                r[f"put_{lab}"] = 0.0; r[f"putk_{lab}"] = 0.0
                lvl = F0 - P
                path = near[(near.index > d0) & (near.EXPIRY == E)]
                path = path[path.index <= E - pd.Timedelta(days=3)]
                hit = path[path.CLOSE <= lvl]
                if len(hit):
                    dh = hit.index[0]; Fh = float(hit.CLOSE.iloc[0]); p_ = PE.get((dh, E))
                    if p_ is not None:
                        p_ = p_[p_.PX > 0]
                        if len(p_):
                            kp = p_.iloc[(p_.STRIKE - Fh).abs().argsort()[:1]]
                            Kp, Pp = float(kp.STRIKE.iloc[0]), float(kp.PX.iloc[0]); payp = max(0.0, Kp - FT)
                            r[f"put_{lab}"] = (Pp * (1 - SLIP - STT) - payp - (ITM_COST * FT if payp > 0 else 0)) / F0
                            r[f"putk_{lab}"] = Kp / F0
            rows.append(r)
    T = pd.DataFrame(rows).sort_values("d")
    print(f"R| months {len(T)}; with an option leg {T.ok.mean() * 100:.0f}%", flush=True)

    def curve(Z, v):
        """equal-weight across the names each month (v = an array aligned with Z's rows) -> CAGR, worst fall"""
        s_ = pd.Series(np.asarray(v, float), index=Z.d.values).groupby(level=0).mean().sort_index()
        eq = (1 + s_).cumprod(); yrs = max(len(s_) / 12, 0.5)
        return (eq.iloc[-1] ** (1 / yrs) - 1) * 100, (eq / eq.cummax() - 1).min() * 100

    T = T.reset_index(drop=True)
    for c_ in [c_ for c_ in T.columns if c_.startswith(("cc_", "put_", "putk_"))]:
        T[c_] = T[c_].astype(float)
    last = T.d.max()
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2019-01-01"), "2019+"), (pd.Timestamp("2011-01-01"), "2011+")):
        Z = T[T.d >= a].reset_index(drop=True)
        print(f"R| ===== {lab}: {Z.sym.nunique()} stocks, {len(Z)} stock-months", flush=True)
        h = curve(Z, Z.sret)
        print(f"R|   HOLD (buy and hold)                         | {h[0]:+6.1f}%/yr worst fall {h[1]:6.1f}%", flush=True)
        for k, kn in (("atm", "ATM"), ("o2", "2% OTM"), ("o5", "5% OTM")):
            for flt, fn in (("all", "every month"), ("up", "only above 200-day avg")):
                w = Z[f"cc_{k}"].notna() & ((Z.up == True) if flt == "up" else True)  # noqa: E712
                m = Z[f"cc_{k}"].fillna(0).where(w, 0.0).values
                pu = Z[f"put_{k}"].fillna(0).where(w, 0.0).values
                cc = curve(Z, Z.sret.values + m); ccp = curve(Z, Z.sret.values + m + pu)
                acct = curve(Z, (Z.sret.values + m + pu + LIQ / 12) / 2)      # 2x capital: half stock, half liquid fund securing the put
                prem = Z.loc[w, f"prem_{k}"].mean() * 100; cal = Z.loc[w, f"called_{k}"].astype(float).mean() * 100
                npu = (Z[f"putk_{k}"].fillna(0).where(w, 0.0) > 0).sum() / max(w.sum(), 1) * 100
                print(f"R|   CC {kn:6} {fn:23} | {cc[0]:+6.1f}%/yr worst {cc[1]:6.1f}% | premium {prem:.1f}%/mo, called away {cal:.0f}% "
                      f"| +PUT on dip (per stock) {ccp[0]:+6.1f}%/yr worst {ccp[1]:6.1f}%, puts in {npu:.0f}% of months "
                      f"| account 2x capital {acct[0]:+5.1f}%/yr worst {acct[1]:6.1f}%", flush=True)
        out = []
        for s_, g_ in Z.groupby("sym"):
            g_ = g_.reset_index(drop=True)
            hh = curve(g_, g_.sret); cc = curve(g_, g_.sret + g_.cc_atm.fillna(0)); cp = curve(g_, g_.sret + g_.cc_atm.fillna(0) + g_.put_atm.fillna(0))
            out.append(f"{s_} {hh[0]:+.0f}/{cc[0]:+.0f}/{cp[0]:+.0f}")
        print("R|   per stock HOLD / CC ATM / CC ATM+PUT %/yr: " + " · ".join(out), flush=True)
    for yv in sorted(T.d.dt.year.unique()):
        z = T[T.d.dt.year == yv].reset_index(drop=True)

        def yr(v):
            return ((1 + pd.Series(np.asarray(v, float), index=z.d.values).groupby(level=0).mean()).prod() - 1) * 100
        print(f"R| year {yv}: hold {yr(z.sret):+5.1f}% | CC ATM {yr(z.sret + z.cc_atm.fillna(0)):+5.1f}% | CC 5% OTM {yr(z.sret + z.cc_o5.fillna(0)):+5.1f}% "
              f"| CC ATM + put {yr(z.sret + z.cc_atm.fillna(0) + z.put_atm.fillna(0)):+5.1f}%", flush=True)


if __name__ == "__main__":
    main()
