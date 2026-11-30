"""Member Direct ETFs: monthly ATH (long-cup) breakouts, entered above the HIGH of the breakout month (30 Nov 2026, Amritpal: "test how
these etf performed after breaking out of a monthly ath long cup by entering at high of the breakout candle").
Universe: the 93 Member Direct ETFs + 5 LICs (data/universe/member_direct.csv) and, for more samples, the app's other ASX ETFs.
Yahoo .AX daily; signals on split-adjusted prices (TradingView's highs - 30 Nov: dividend-adjusted highs faked breakouts), P&L with
dividends (total return); data glitches cut (super_sip.load style).
Signal (app's month-close rule): a completed MONTH closes above the all-time high (highest high of all earlier months); base = months since
that high. Kinds: BASE12 (>= 12 months), BASE24 (>= 24), LONGCUP (>= 36 months AND the low inside the cup >= 30% below the high).
Entry: buy-stop at the breakout month's HIGH + 0.15%, live for the next 3 months, only while the last weekly close is above a rising
30-week SMA; fill = the stop, or the open if it gaps above. Also the plain version: buy at the next month's first open (CLOSE).
Exit: weekly close below the 30-week SMA -> next open.
Super costs: A$10 a trade on a A$2,000 position (0.5% a side) + 0.1% spread; tax on the gain 15% (< 12 months) / 10% (longer).
Portfolio (the satellite): 3 equal slots, idle money in the Member Direct cash account (RBA cash rate + 1%, taxed 15%), compared with
holding the Growth basket (IVV 40 / NDQ 20 / STW 25 / GOLD 15, quarterly) and with IVV. Prints R| lines."""
import os
import sys

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import super_basket as SB  # noqa: E402
import super_sip as S  # noqa: E402

COST = 0.005 * 2 + 0.001
EXTRA = ("VAS A200 IOZ STW VHY MVW ISO OZR QFN VGS IWLD VGAD VEU IVV VTS NDQ HNDQ QUAL MOAT IHVV SEMI HACK RBTZ FANG ETHI ASIA VAE IAA VGE "
         "IEM NDIA IIND GRIN IZZ IJP IEU VEQ F100 VDHG DHHF VAP GOLD QAU ETPMAG VAF IAF AAA").split()


def load(codes):
    out = {}
    for i in range(0, len(codes), 80):
        ch = [c + ".AX" for c in codes[i:i + 80]]
        d = yf.download(ch, start="2000-01-01", auto_adjust=False, progress=False, group_by="column", threads=True)
        for t in ch:
            try:   # signals on split-adjusted prices (what TradingView shows); F = dividend factor for total-return P&L
                x = pd.DataFrame({k: d[k][t] for k in ("Open", "High", "Low", "Close", "Adj Close")}).dropna()
                x["F"] = x["Adj Close"] / x["Close"]
            except Exception:  # noqa: BLE001
                continue
            x = x[(x.Close > 0) & (x.High >= x.Low)]
            if len(x) < 400:
                continue
            r = np.log(x.Close).diff().abs(); bad = r[r > 0.35]
            if len(bad):
                x = x[x.index > bad.index[-1]]
            if len(x) >= 400:
                out[t[:-3]] = x
    return out


def trades(code, x):
    D = x.index; o, h, c = x.Open.to_numpy(), x.High.to_numpy(), x.Close.to_numpy()
    W = x.Close.resample("W-FRI").last(); S30 = W.rolling(30).mean()
    upw = (W > S30) & (S30 > S30.shift(4)); belw = W < S30
    wi = W.index.searchsorted(D, side="left") - 1                  # last completed week before day d
    M = x.resample("ME").agg({"High": "max", "Low": "min", "Close": "last"})
    out = []
    mH, mL, mC = M.High.to_numpy(), M.Low.to_numpy(), M.Close.to_numpy()
    for k in range(13, len(M) - 1):
        prev = mH[:k]; a = int(np.argmax(prev)); base = k - a
        if not (mC[k] > prev.max() and base >= 12):
            continue
        depth = mL[a + 1:k].min() / prev.max() - 1 if k > a + 1 else 0
        kind = "LONGCUP" if base >= 36 and depth <= -0.30 else ("BASE24" if base >= 24 else "BASE12")
        m_end = M.index[k]; start = D.searchsorted(m_end, side="right")
        if start >= len(D):
            continue
        for entry in ("HIGH", "CLOSE"):
            j = None; px = None
            if entry == "CLOSE":
                j = start; px = o[j]
            else:
                stop = mH[k] * 1.0015; lim = D.searchsorted(m_end + pd.DateOffset(months=3), side="right")
                for d in range(start, min(lim, len(D))):
                    w = wi[d]
                    if w < 0 or not upw.iloc[w]:
                        continue
                    if h[d] >= stop:
                        j = d; px = max(o[d], stop); break
            if j is None:
                continue
            xd = None; xp = None
            for d in range(j + 1, len(D)):
                w = wi[d]
                if w >= 0 and belw.iloc[w] and W.index[w] > D[j]:
                    xd = d; xp = o[d]; break
            open_ = xd is None
            if open_:
                xd = len(D) - 1; xp = c[-1]
            Fv = x.F.to_numpy(); g = (xp * Fv[xd]) / (px * Fv[j]) - 1 - COST; held = (D[xd] - D[j]).days
            net = g - (g * (0.10 if held >= 365 else 0.15) if g > 0 else 0)
            out.append(dict(code=code, kind=kind, entry=entry, month=str(M.index[k].date())[:7], base=base, depth=round(depth * 100),
                            ed=D[j], xd=D[xd], ret=g, net=net, days=held, open=open_))
    return out


def port(T, cash, D, slots=3):
    """3 equal slots of the sleeve; money waits in cash. Trades in time order, first-come."""
    T = T.sort_values("ed"); ev = []
    for i, r in T.iterrows():
        ev.append((r.ed, 1, i)); ev.append((r.xd, 0, i))
    ev.sort(key=lambda z: (z[0], z[1]))
    eq = 1.0; held = {}; free = slots; curve = {}
    cr = cash.reindex(D, method="ffill")
    last = D[0]
    for t, kind, i in ev:
        g = cr.asof(t) / cr.asof(last) if t > last else 1.0
        idle = eq - sum(v for v in held.values())
        eq += idle * (g - 1); last = t
        if kind == 1 and free > 0 and i not in held:
            held[i] = eq / slots; free -= 1
        elif kind == 0 and i in held:
            eq += held.pop(i) * T.loc[i, "net"]; free += 1
        curve[t] = eq
    cv = pd.Series(curve).sort_index()
    return cv


def main():
    U = S.U; codes = sorted(set(U[U.type.isin(["etf", "lic"])].code) | set(EXTRA))
    X = load(codes); md = set(U.code)
    print(f"R| loaded {len(X)} ETFs/LICs ({sum(c in md for c in X)} in Member Direct)", flush=True)
    T = pd.DataFrame([t for c, x in X.items() for t in trades(c, x)])
    T = T[T.ed >= "2008-01-01"]
    for uni, Z0 in (("Member Direct", T[T.code.isin(md)]), ("all ASX ETFs tested", T)):
        print(f"R| ===== {uni}", flush=True)
        for entry in ("HIGH", "CLOSE"):
            for kind in ("LONGCUP", "BASE24", "BASE12", "ALL"):
                Z = Z0[(Z0.entry == entry) & ((Z0.kind == kind) if kind != "ALL" else True)]
                if not len(Z):
                    print(f"R|   {entry:5} {kind:7}: none", flush=True); continue
                z3 = Z[Z.ed >= "2021-01-01"]
                print(f"R|   {entry:5} {kind:7}: n {len(Z):3} won {(Z.net > 0).mean() * 100:3.0f}% avg {Z.ret.mean() * 100:+6.1f}% after tax {Z.net.mean() * 100:+6.1f}% "
                      f"median {Z.net.median() * 100:+5.1f}% hold {Z.days.median():4.0f}d open {int(Z.open.sum())} | 2021+ n {len(z3)} avg {z3.net.mean() * 100 if len(z3) else 0:+5.1f}%", flush=True)
    L = T[(T.entry == "HIGH") & (T.kind == "LONGCUP") & T.code.isin(md)].sort_values("ed")
    print("R| LONGCUP trades (Member Direct, entry above the breakout month's high): " + " | ".join(
        f"{r.code} {r.month} base {r.base}m cup {r.depth}% {r.ed:%Y-%m}->{'open' if r.open else format(r.xd, '%Y-%m')} {r.net * 100:+.0f}%" for r in L.itertuples()), flush=True)
    # satellite portfolio vs the basket, from 2016
    Pc = pd.DataFrame({c: X[c]['Adj Close'] for c in X}).sort_index().ffill(limit=5)
    cash = SB.S.td_series(Pc.index)                                   # TD proxy (cash rate + 0.75%, taxed) ~ the cash account
    F = S.features(Pc.assign(TD=cash))
    for st in ("2016-01-01", "2021-01-01", "2023-01-01"):
        cells = []
        for nm, sel in (("BASE12+ high entry", (T.entry == "HIGH") & T.code.isin(md)), ("BASE24+ high entry", (T.entry == "HIGH") & T.code.isin(md) & T.kind.isin(["BASE24", "LONGCUP"])),
                        ("LONGCUP high entry", (T.entry == "HIGH") & T.code.isin(md) & (T.kind == "LONGCUP"))):
            Z = T[sel & (T.ed >= st)].reset_index(drop=True)
            if not len(Z):
                cells.append(f"{nm}: none"); continue
            cv = port(Z, cash, Pc.index[Pc.index >= st])
            yrs = (Pc.index[-1] - pd.Timestamp(st)).days / 365.25
            cg = (cv.iloc[-1] ** (1 / yrs) - 1) * 100; dd = (cv / cv.cummax() - 1).min() * 100
            cells.append(f"{nm}: {cg:+5.1f}%/yr fall {dd:5.1f}% ({len(Z)} signals)")
        P2 = Pc.assign(TD=cash)
        o = SB.run(P2, F, SB.fixed({"IVV": .40, "NDQ": .20, "STW": .25, "GOLD": .15}), pd.Timestamp(st))
        print(f"R| from {st[:4]} | " + " | ".join(cells) + f" | Growth basket (SIP) TWR {o['twr'] * 100:+5.1f}%/yr fall {o['dd'] * 100:5.1f}%", flush=True)


if __name__ == "__main__":
    main()
