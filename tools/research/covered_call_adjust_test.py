"""How people run covered calls: adjustments, the wheel, and a martingale (2 Dec 2026, Amritpal after claude/covered-call-put-on-dip-
largecaps-test.md: "How some people do it. Do they adjust call and puts" -> "Yes and also if I martingale that I buy back the call when
itm and sell twice the lots").

Data: optcc-* branches (NSE bhavcopies 2011-2026, CE + PE, strikes 0.85-1.15x the near future, nearest 3 expiries) for RELIANCE HDFCBANK
ICICIBANK TCS INFY BHARTIARTL ITC LT SBIN KOTAKBANK TATASTEEL TATAMOTORS(+TMPV). Daily simulation per stock in exchange prices: stock P&L
from Yahoo daily returns (dividends in) on the near-future price, short options marked at the daily close (settle if untraded; a
strike outside the data = its intrinsic value), sells at close - 1%, buys at close + 1%, STT 0.1% of sold premium, 0.2% of the stock
when an option is settled in the money (physical delivery). A day whose futures move disagrees with Yahoo by > 25% (split / bonus /
demerger) closes the options at the previous close and rescales. Calls are sold right after each monthly expiry (and at the start).
  HOLD    own the stock
  CC      own the stock + 1 call: ATM, or the first strike >= 5% above the price; held to expiry
  ROLL    CC 5%, and when a close is above the strike (2+ sessions left): buy it back, sell next month's call >= 5% above the price
  HALF    CC 5%, and when the call is worth <= 50% of its sale price: buy it back, sell a new one >= 5% above (same month if 8+ sessions
          left, else next month)
  WHEEL   no stock to start: sell a put <= 2% below the price (cash-secured, cash earns 6.5%); assigned -> own the stock and sell calls
          >= 2% above; called away -> back to cash and puts. Never stock + put together.
  MART    CC (ATM or 5% OTM); when a close is above the strike: buy back ALL the calls, sell 2x as many next-month calls (>= 5% above /
          ATM); after a month whose calls expire worthless, back to 1. Only 1 lot is covered by the stock; the rest are NAKED.
          Also capped at 8 lots. MARTEXP5: no buy-back; after a month that expires in the money, sell 2x lots next month. Margin for naked calls ~ 20% of their value is reported, not funded.
Results equal-weight across the stocks (daily): return a year, worst fall; periods last 2y, 2019+, 2011+. Prints R| lines."""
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


class Chain:
    def __init__(self, g):
        o = g[(g.INST == "OPT") & (g.PX > 0)]
        self.q = {(d, e, t): dict(zip(x.STRIKE, x.PX)) for (d, e, t), x in o.groupby(["Date", "EXPIRY", "TYPE"])}

    def px(self, d, e, t, k, F):
        v = self.q.get((d, e, t), {}).get(k)
        intr = max(0.0, F - k) if t == "CE" else max(0.0, k - F)
        return max(v, intr) if v is not None else intr

    def strike(self, d, e, t, target, side):
        ks = sorted(self.q.get((d, e, t), {}).keys())
        if not ks:
            return None
        if side == "atm":
            return min(ks, key=lambda k: abs(k - target))
        if side == "up":
            c = [k for k in ks if k >= target * 0.999]
            return c[0] if c else None
        c = [k for k in ks if k <= target * 1.001]
        return c[-1] if c else None


def sim(nm, g, y, ver):
    fut = g[g.INST == "FUT"].sort_values(["Date", "EXPIRY"])
    near = fut.groupby("Date").first(); days = [d for d in near.index if d in y.index]
    if len(days) < 60:
        return None
    exps = sorted(fut.EXPIRY.unique())
    CH = Chain(g); yr = y.pct_change()
    pos = []            # short options: dict(t, k, e, n, p)
    F0 = float(near.loc[days[0], "CLOSE"])
    PUTV = ver.startswith("PUT")
    stock = 0.0 if ver == "WHEEL" or PUTV else 1.0
    cash = F0 if ver == "WHEEL" or PUTV else 0.0
    LO = near.reindex(days).LOW.astype(float).values                     # near-future daily lows (same units as the strikes)

    def support(i, F):
        """2 Dec 2026: the next major support below the price = the nearest daily swing low (lowest of 10 sessions each side, last 250
        sessions, known 10 sessions later) at least 3% under the price and within 15%; none -> 10% under."""
        best = None
        for j in range(max(10, i - 250), i - 9):
            lj = LO[j]
            if np.isfinite(lj) and lj == np.nanmin(LO[j - 10:j + 11]) and F * 0.85 <= lj <= F * 0.97:
                best = lj if best is None else max(best, lj)
        return best if best is not None else F * 0.90
    mult = 1; maxn = 1; out = []; prevF = F0; pd_ = days[0]; ruin = False
    SV = stock * F0                                                      # stock value (moves with Yahoo's daily return, dividends in)
    DA = np.array(days, dtype="datetime64[ns]")
    cap = 8 if ver.endswith("C8") else 10 ** 9
    mart = ver.startswith("MART"); mstrike = "atm" if "ATM" in ver else "up"; mpct = 1.0 if "ATM" in ver else 1.05
    pct = {"CCATM": 1.0, "CC5": 1.05, "ROLL": 1.05, "HALF": 1.05}.get(ver, 1.05)
    sidek = "atm" if ver == "CCATM" else "up"
    def nleft(d, e):
        return int(np.searchsorted(DA, np.datetime64(e), side="right") - np.searchsorted(DA, np.datetime64(d), side="right"))

    def nxt_exp(d, min_sess=1):
        for e in exps:
            if e >= d and nleft(d, e) >= min_sess:
                return e
        return None

    def sell(d, F, t, target, side, n, min_sess=1):
        nonlocal cash
        e = nxt_exp(d, min_sess)
        if e is None:
            return False
        k = CH.strike(d, e, t, target, side)
        if k is None:
            return False
        p = CH.px(d, e, t, k, F)
        if p <= 0:
            return False
        cash += n * p * (1 - SLIP - STT); pos.append(dict(t=t, k=k, e=e, n=n, p=p))
        return True

    def buyback(d, F, x):
        nonlocal cash
        cash -= x["n"] * CH.px(d, x["e"], x["t"], x["k"], F) * (1 + SLIP); pos.remove(x)

    for i, d in enumerate(days):
        F = float(near.loc[d, "CLOSE"]); kday = 1.0
        if i:
            r = y.loc[d] / y.loc[pd_] - 1 if np.isfinite(y.loc[d] / y.loc[pd_]) else 0.0     # since the last day WITH option data
            if abs(F / prevF - (1 + r)) > 0.15 and abs(F / prevF - 1) <= 0.25:
                r = F / prevF - 1                                        # a bad Yahoo print: use the futures move that day
            if abs(F / prevF - 1) > 0.25 and abs(F / prevF - (1 + r)) <= 0.25 and pos and \
                    all(x["k"] not in CH.q.get((d, x["e"], x["t"]), {}) for x in pos):
                r = 0.0                                                  # 2 Dec 2026: Yahoo not adjusted for a split / bonus the
                                                                         # exchange already applied (BAJFINANCE, HAL): open strikes are gone
            if abs(F / prevF - (1 + r)) > 0.25:                          # split / bonus / demerger: close options, rescale to the new units
                for x in list(pos):
                    cash -= x["n"] * CH.px(pd_, x["e"], x["t"], x["k"], prevF) * (1 + SLIP); pos.remove(x)
                kf = F / (prevF * (1 + r)); cash *= kf; SV *= kf; kday = kf
            SV *= 1 + r
            if (ver == "WHEEL" or PUTV) and cash > 0:
                cash += cash * LIQ / 252
        # expiries today
        expired = [x for x in pos if x["e"] <= d]
        otm_all = True
        for x in expired:
            intr = max(0.0, F - x["k"]) if x["t"] == "CE" else max(0.0, x["k"] - F)
            if intr > 0:
                otm_all = False
                if ver == "WHEEL" and x["t"] == "PE":                    # assigned: buy the stock at the strike
                    cash -= x["n"] * (x["k"] + ITM_COST * F); stock += x["n"]; SV += x["n"] * F
                elif ver == "WHEEL" and x["t"] == "CE":                  # called away: stock delivered at the strike
                    cash += x["n"] * (x["k"] - ITM_COST * F); stock -= x["n"]; SV = max(0.0, SV - x["n"] * F)
                else:
                    cash -= x["n"] * (intr + ITM_COST * F)
            pos.remove(x)
        if mart and expired:
            mult = 1 if otm_all else (min(mult * 2, cap) if ver.startswith("MARTEXP") else mult)
        # stock in WHEEL: stock value is held as shares; equity = cash + stock*F
        # adjustments
        left = lambda x: nleft(d, x["e"])  # noqa: E731
        if ver == "ROLL":
            for x in list(pos):
                if F > x["k"] and left(x) >= 2:
                    buyback(d, F, x); sell(d, F, "CE", F * 1.05, "up", 1, min_sess=left(x) + 1)
        if ver == "HALF":
            for x in list(pos):
                if CH.px(d, x["e"], "CE", x["k"], F) <= 0.5 * x["p"] and left(x) >= 1:
                    lf = left(x); buyback(d, F, x); sell(d, F, "CE", F * 1.05, "up", 1, min_sess=8 if lf >= 8 else lf + 1)
        if ver in ("PUTSUP", "PUT5"):                                    # roll down and out when a close breaks the strike, never take delivery
            for x in list(pos):
                if F < x["k"] and left(x) >= 2:
                    lf = left(x); buyback(d, F, x)
                    sell(d, F, "PE", support(i, F) if ver == "PUTSUP" else F * 0.95, "down", 1, min_sess=lf + 1)
        if mart and not ver.startswith("MARTEXP"):
            if pos and F > pos[0]["k"] and left(pos[0]) >= 2:
                lf = left(pos[0])
                for x in list(pos):
                    buyback(d, F, x)
                mult = min(mult * 2, cap)
                sell(d, F, "CE", F * mpct, mstrike, mult, min_sess=lf + 1)
        # (re)open after expiry / at the start
        if not pos and i + 1 < len(days):
            if ver == "HOLD":
                pass
            elif PUTV:
                sell(d, F, "PE", support(i, F) if ver.startswith("PUTSUP") else F * 0.95, "down", 1, min_sess=5)
            elif ver == "WHEEL":
                if stock > 0:
                    sell(d, F, "CE", F * 1.02, "up", 1, min_sess=5)
                else:
                    sell(d, F, "PE", F * 0.98, "down", 1, min_sess=5)
            elif mart:
                sell(d, F, "CE", F * mpct, mstrike, mult, min_sess=5)
            else:
                sell(d, F, "CE", F * pct, sidek, 1, min_sess=5)
        n_short = sum(x["n"] for x in pos if x["t"] == "CE"); maxn = max(maxn, n_short)
        opt_val = sum(x["n"] * CH.px(d, x["e"], x["t"], x["k"], F) for x in pos)
        eq = cash + SV - opt_val
        out.append((d, eq, F, kday))
        prevF = F; pd_ = d
        if eq <= 0:
            ruin = True; break
    s = pd.DataFrame(out, columns=["d", "val", "F", "k"]).set_index("d")
    base = s.F.iloc[0] if ver != "WHEEL" and not PUTV else s.val.iloc[0]
    s["ret"] = (s.val / (s.val.shift(1) * s.k) - 1).fillna(0)      # a split / bonus day changes the units, not the wealth
    # equity can go <= 0 for the martingale: cap the damage at -100% of the stock unit
    s["ret"] = s.ret.clip(lower=-1.0)
    if ruin:
        print(f"R| {nm} {ver}: account wiped out on {s.index[-1].date()} (max {maxn} lots short)", flush=True)
    return s.ret, maxn


def main():
    D = load()
    Y = yf.download([n + ".NS" for n in NAMES if n != "TATAMOTORS"] + ["TMPV.NS"], start="2010-01-01", auto_adjust=True, progress=False)["Close"]
    Y.columns = [c.replace(".NS", "") for c in Y.columns]; Y["TATAMOTORS"] = Y["TMPV"]
    VERS = ["HOLD", "ROLL", "HALF", "PUTSUP", "PUTSUPX", "PUT5"]
    R = {v: {} for v in VERS}; MX = {v: {} for v in VERS}
    for nm in NAMES:
        g = D[D.SYMBOL == nm]; y = Y[nm].dropna() if nm in Y else None
        if g.empty or y is None or y.empty:
            continue
        for v in VERS:
            try:
                res = sim(nm, g, y, v)
            except Exception as ex:  # noqa: BLE001
                print(f"R| {nm} {v} error {ex}", flush=True); continue
            if res:
                R[v][nm], MX[v][nm] = res
        print(f"R| {nm} done", flush=True)
    NMV = dict(HOLD="hold the stock", CCATM="covered call ATM, hold to expiry", CC5="covered call 5% OTM, hold to expiry",
               ROLL="5% OTM + roll up & out when ITM", HALF="5% OTM + close at 50%, sell again", WHEEL="wheel (put -> stock -> call), 2% OTM",
               MARTATM="martingale ATM (2x lots when ITM)", MART5="martingale 5% OTM (2x lots when ITM)", MART5C8="martingale 5% OTM, max 8 lots", MARTEXP5="2x lots next month after an ITM expiry, 5% OTM",
               PUTSUP="put at next support, roll down when broken", PUTSUPX="put at next support, pay & re-sell at expiry",
               PUT5="put 5% below, roll down when broken")
    last = max(s.index.max() for s in R["HOLD"].values())
    for a, lab in ((last - pd.DateOffset(years=2), "last 2y"), (pd.Timestamp("2019-01-01"), "2019+"), (pd.Timestamp("2011-01-01"), "2011+")):
        print(f"R| ===== {lab}", flush=True)
        for v in VERS:
            if not R[v]:
                continue
            P = pd.DataFrame({k: s[s.index >= a] for k, s in R[v].items() if (s.index >= a).any()}).fillna(0)
            if P.empty:
                print(f"R|   {NMV[v]:40} | every stock wiped out before this period", flush=True); continue
            pr = P.mean(axis=1); eq = (1 + pr).cumprod(); yrs = max((pr.index[-1] - pr.index[0]).days / 365.25, 0.5)
            per = {k: ((1 + P[k]).prod() ** (1 / yrs) - 1) * 100 for k in P}
            wst = min(per.values())
            dd_ = eq / eq.cummax() - 1; tr = dd_.idxmin(); pk = eq[:tr].idxmax(); rc = eq[tr:][eq[tr:] >= eq[pk]]
            print(f"R|   {NMV[v]:40} | {(eq.iloc[-1] ** (1 / yrs) - 1) * 100:+6.1f}%/yr worst fall {(eq / eq.cummax() - 1).min() * 100:6.1f}% "
                  f"(high {pk.date()} -> low {tr.date()}, back by {rc.index[0].date() if len(rc) else 'not yet'}) | "
                  f"worst stock {min(per, key=per.get)} {wst:+.0f}%/yr" + (f" | most lots short {max(MX[v].values())}" if v.startswith("MART") else ""), flush=True)
    for v in VERS:                                                       # 2 Dec 2026: how it feels day to day (2011+ and last 2 years)
        if not R[v]:
            continue
        for a, lab in ((pd.Timestamp("2011-01-01"), "2011+"), (last - pd.DateOffset(years=2), "last 2y")):
            P = pd.DataFrame({k: s[s.index >= a] for k, s in R[v].items() if (s.index >= a).any()}).fillna(0).mean(axis=1)
            eq = (1 + P).cumprod(); hi = eq.cummax(); under = eq < hi * 0.9999
            runs, cur, start = [], 0, None
            for d_, u in under.items():
                if u:
                    cur += 1; start = start or d_
                else:
                    if cur:
                        runs.append((cur, start, d_))
                    cur, start = 0, None
            if cur:
                runs.append((cur, start, None))
            lr = max(runs, key=lambda x: x[0]) if runs else (0, None, None)
            w5 = P.nsmallest(3)
            wk = (1 + P).resample("W-FRI").prod() - 1; mo = (1 + P).resample("ME").prod() - 1
            print(f"R| daily {lab} {NMV[v]}: worst days " + ", ".join(f"{d_.date()} {x * 100:+.1f}%" for d_, x in w5.items())
                  + f" | red days {(P < 0).mean() * 100:.0f}% | days down >1% {(P < -0.01).sum() / max(len(P) / 252, 0.5):.0f} a year"
                  + f" | worst week {wk.min() * 100:+.1f}% worst month {mo.min() * 100:+.1f}%, red months {(mo < 0).mean() * 100:.0f}%"
                  + f" | longest below its high {lr[0]} sessions ({lr[1].date() if lr[1] is not None else '-'} -> "
                  + f"{lr[2].date() if lr[2] is not None else 'still below'})", flush=True)
    for v in VERS:
        if not R[v]:
            continue
        P = pd.DataFrame(R[v]).fillna(0).mean(axis=1)
        ys = (1 + P).groupby(P.index.year).prod() - 1
        print(f"R| by year {NMV[v]}: " + " ".join(f"{k}:{x * 100:+.0f}" for k, x in ys.items()), flush=True)


if __name__ == "__main__":
    main()
