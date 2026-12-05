"""5 Dec 2026 (Amritpal: a full Bank Nifty futures lot is too big for the account -> trade the Top Bottom signal with options instead:
"buy a put or call alone, delta should be matching a future movement" / debit spread. "Yes" to the test).
Signals: the live Top Bottom engine on Bank Nifty futures (tools/topbottom_backtest.py run_live, both sides, buffer 0.05%, entry-day
stop 1%, max stop 2%, breakeven at 2%, gap rule 1%) - exactly the trades the futures bot would take.
Option prices: NSE end-of-day Bank Nifty MONTHLY options (data branches opt-*, files o_*.csv.gz in OPT_DIR), 2016-01 -> 2026-12.
The futures fill happens intraday, the data is end of day: each option leg is priced at that day's close moved by its Black-76 delta x
(futures fill - futures close), delta from the leg's own implied vol at the close (SETTLE when no CLOSE trade).
Variants (lot = 30 for every year so rupees compare; costs 1% of premium or 1 point per leg per side, whichever is more, + Rs 40/order):
  FUT   : 1 futures lot (cost 0.03% a side)
  ATM1  : buy the ATM option (call on buys, put on sells), near month (next month if <= 7 days left); rolled at expiry
  ATM2  : same, always the NEXT month (less time decay)
  ITM2  : 2% in the money, near month (moves ~0.65 x the future)
  SPR   : debit spread - buy ATM, sell the strike 1.5% further out (rounded to 100), near month
Prints R| lines: trades, win %, avg / worst trade, total, max drawdown (trade sequence), Rs per year, % of max loss risked, by year."""
import glob, math, os, sys
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
import topbottom_backtest as tbb  # noqa: E402
LOT = 30; R = 0.065
OPT_DIR = os.environ.get("OPT_DIR", "opt")


def N(z):
    return 0.5 * (1 + math.erf(z / 2 ** 0.5))


def b76(F, K, T, s, cp):
    if T <= 0 or s <= 0:
        return max(0.0, (F - K) if cp == "CE" else (K - F)), (1.0 if (cp == "CE" and F > K) else -1.0 if (cp == "PE" and F < K) else 0.0)
    v = s * math.sqrt(T); d1 = (math.log(F / K) + v * v / 2) / v; d2 = d1 - v; df = math.exp(-R * T)
    if cp == "CE":
        return df * (F * N(d1) - K * N(d2)), df * N(d1)
    return df * (K * N(-d2) - F * N(-d1)), -df * N(-d1)


def iv(px, F, K, T, cp):
    lo, hi = 0.01, 3.0
    if T <= 0 or px <= 0:
        return 0.15
    for _ in range(50):
        m = (lo + hi) / 2
        if b76(F, K, T, m, cp)[0] > px:
            hi = m
        else:
            lo = m
    return (lo + hi) / 2


fut = pd.read_csv(os.path.join(HERE, "..", "..", "data", "futures", "BANKNIFTY.csv"), parse_dates=["Date"]).set_index("Date")
fut = fut[["Open", "High", "Low", "Close"]].dropna(); fut = fut[fut.High >= fut.Low]
O = pd.concat([pd.read_csv(f, parse_dates=["Date", "EXPIRY"]) for f in sorted(glob.glob(os.path.join(OPT_DIR, "o_*.csv.gz")))])
O = O[(O.SYMBOL == "BANKNIFTY") & (O.INST == "OPT")].drop_duplicates(["Date", "EXPIRY", "STRIKE", "TYPE"])
O["PX"] = O.CLOSE.where((O.VOL > 0) & (O.CLOSE > 0), O.SETTLE)
Q = {(d, e, k, t): p for d, e, k, t, p in zip(O.Date, O.EXPIRY, O.STRIKE, O.TYPE, O.PX)}
EXP = {d: sorted(g.unique()) for d, g in O.groupby("Date").EXPIRY}
STR = {}
for (d, e), g in O.groupby(["Date", "EXPIRY"]).STRIKE:
    STR[(d, e)] = np.sort(g.unique())
d0 = O.Date.min()
P = tbb.Params(mode="live", buffer_pct=0.05, day_sl_pct=1.0, max_sl_pct=2.0, be_pct=2.0, gap_pct=1.0)
T = tbb.run_live(fut[fut.index >= d0 - pd.Timedelta(days=60)], P)
T = T[pd.to_datetime(T.EntryDate) >= d0]
fc = fut.Close


def leg_px(d, e, k, t, Ffill):
    """option price for a fill at futures price Ffill on day d (close +/- delta move)."""
    p = Q.get((d, e, k, t))
    if p is None or not np.isfinite(p) or p <= 0:
        return None
    F = float(fc.get(d, np.nan))
    if not np.isfinite(F):
        return None
    Ty = max((e - d).days, 0) / 365
    s = iv(p, F, k, Ty, t); _, dl = b76(F, k, Ty, s, t)
    return max(0.05, p + dl * (Ffill - F))


def pick(d, side, var, Ffill):
    ex = [e for e in EXP.get(d, []) if e >= d]
    if not ex:
        return None
    e = ex[0] if (ex[0] - d).days > 7 else (ex[1] if len(ex) > 1 else None)
    if var == "ATM2":
        e = ex[1] if (ex[0] - d).days > 7 and len(ex) > 1 else (ex[2] if len(ex) > 2 else None)
    if e is None:
        return None
    S = STR.get((d, e))
    if S is None or not len(S):
        return None
    t = "CE" if side > 0 else "PE"
    atm = S[np.abs(S - Ffill).argmin()]
    if var == "ITM2":
        k = S[np.abs(S - Ffill * (1 - 0.02 * side)).argmin()]; return e, [(k, t, 1)]
    if var == "SPR":
        k2 = S[np.abs(S - Ffill * (1 + 0.015 * side)).argmin()]
        if k2 == atm:
            return None
        return e, [(atm, t, 1), (k2, t, -1)]
    return e, [(atm, t, 1)]


def cost(px):
    return max(1.0, 0.01 * px) * LOT + 40


def run_var(var):
    out = []
    for _, tr in T.iterrows():
        a = pd.Timestamp(tr.EntryDate); b = pd.Timestamp(tr.ExitDate) if pd.notna(tr.get("ExitDate")) else fc.index[-1]
        side = 1 if str(tr.Side).upper().startswith("B") or str(tr.Side).upper() == "LONG" else -1
        Fin = float(tr.get("Fill", tr.get("Entry"))); Fout = float(tr.get("ExitFill", tr.get("Exit", fc.get(b))) or fc.get(b))
        if var == "FUT":
            pnl = side * (Fout - Fin) * LOT - 0.0003 * (Fin + Fout) * LOT - 80
            out.append(dict(d=a, pnl=pnl, risk=None)); continue
        if a not in fc.index or b not in fc.index:
            continue
        pk = pick(a, side, var, Fin)
        if not pk:
            continue
        e, legs = pk; cur = a; Fcur = Fin; pnl = 0.0; risk = None; ok = True
        while True:
            px_in = [leg_px(cur, e, k, t, Fcur) for k, t, q in legs]
            if any(p is None for p in px_in):
                ok = False; break
            debit = sum(q * p for (k, t, q), p in zip(legs, px_in))
            if risk is None:
                risk = debit * LOT
            last = b if b <= e else e
            if last not in fc.index:
                last = fc.index[fc.index <= last][-1]
            Fend = Fout if last == b else float(fc[last])
            px_out = []
            for k, t, q in legs:
                if last == e:                     # settle at intrinsic on expiry
                    px_out.append(max(0.0, (Fend - k) if t == "CE" else (k - Fend)))
                else:
                    p_ = leg_px(last, e, k, t, Fend)
                    px_out.append(p_ if p_ is not None else max(0.0, (Fend - k) if t == "CE" else (k - Fend)))
            pnl += sum(q * (po - pi) for (k, t, q), pi, po in zip(legs, px_in, px_out)) * LOT - sum(cost(p) for p in px_in) - sum(cost(p) for p in px_out)
            if last >= b:
                break
            nxt = fc.index[fc.index > last]
            if not len(nxt):
                break
            cur = last; Fcur = float(fc[last]); pk = pick(cur, side, var, Fcur)   # roll at the expiry-day close into the new ATM
            if not pk:
                ok = False; break
            e, legs = pk
        if ok:
            out.append(dict(d=a, pnl=pnl, risk=risk))
    return pd.DataFrame(out)


end = fc.index[-1]
print(f"R| Top Bottom Bank Nifty trades {len(T)} from {T.EntryDate.min()} to {T.EntryDate.max()}; option data {d0.date()} -> {O.Date.max().date()}", flush=True)
for var, lab in (("FUT", "1 futures lot"), ("ATM1", "ATM option, near month"), ("ATM2", "ATM option, next month"),
                 ("ITM2", "2% ITM option, near month"), ("SPR", "debit spread ATM / 1.5% out, near month")):
    D = run_var(var)
    if not len(D):
        print(f"R| {lab}: no trades", flush=True); continue
    eq = D.pnl.cumsum(); dd = (eq - eq.cummax().clip(lower=0)).min(); yrs = (end - D.d.min()).days / 365.25
    by = D.groupby(D.d.dt.year).pnl.sum()
    w = lambda days: D[D.d >= end - pd.Timedelta(days=days)].pnl.sum()  # noqa: E731
    rk = f" | avg paid Rs {D.risk.mean():,.0f} (max loss), worst trade = {D.pnl.min() / D.risk.mean() * 100:.0f}% of it" if D.risk.notna().any() else ""
    print(f"R| {lab}: {len(D)} trades, won {(D.pnl > 0).mean() * 100:.0f}%, avg Rs {D.pnl.mean():+,.0f}, worst Rs {D.pnl.min():+,.0f}, "
          f"total Rs {D.pnl.sum():+,.0f} = Rs {D.pnl.sum() / yrs:+,.0f}/yr, worst run Rs {dd:,.0f}, last 1y Rs {w(365):+,.0f}, last 3y Rs {w(1095):+,.0f}{rk}", flush=True)
    print(f"R| {lab} by year: " + ", ".join(f"{y} {v / 1000:+.0f}k" for y, v in sorted(by.items(), reverse=True)), flush=True)
