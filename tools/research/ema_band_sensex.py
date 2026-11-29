"""21-EMA high / low band with an 8-EMA trigger - Sensex pilot (29 Nov 2026, Amritpal: "21 ema high and low band on chart. 8 ema crosses
21 ema high gives buy signal, exit close below low of 21 ema. Check on Sensex pilot").
Band: EMA(21) of the HIGHS (upper) and EMA(21) of the LOWS (lower). Fast line: EMA(8) of the CLOSES.
Buy: EMA8 crosses above the upper band (EMA8 <= upper the bar before, > upper now). Exit: a CLOSE below the lower band. Long only.
Fill at the next bar's open (also shown: at the signal close). Cost 0.05% a round trip (index futures / ETF). Compounded, 1x.
Data: Yahoo ^BSESN daily from 1997; weekly bars built from it. Prints R| lines; recent periods first."""
import numpy as np
import pandas as pd
import yfinance as yf

COST = 0.0005


def load():
    d = yf.download("^BSESN", start="1997-01-01", progress=False, auto_adjust=False)
    d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]; d.index = pd.to_datetime(d.index).tz_localize(None)
    d = d[["Open", "High", "Low", "Close"]].dropna(); d = d[(d.High >= d.Low) & (d.Low > 0)]
    bad = (d.Open <= 0) | (d.Open > d.High * 1.001) | (d.Open < d.Low * 0.999)
    d.loc[bad, "Open"] = d.Close.shift(1)[bad]                      # Yahoo's old Sensex rows: open missing -> previous close
    return d.dropna()


def run(d, fill="next", fast=8, slow=21):
    up = d.High.ewm(span=slow, adjust=False).mean(); lo = d.Low.ewm(span=slow, adjust=False).mean(); f = d.Close.ewm(span=fast, adjust=False).mean()
    o, c = d.Open.to_numpy(), d.Close.to_numpy(); U, L, F = up.to_numpy(), lo.to_numpy(), f.to_numpy(); idx = d.index; n = len(d)
    pos, ent, ed = 0, 0.0, None; tr = []; inmk = 0
    for i in range(60, n):
        if pos:
            inmk += 1
        buy = F[i - 1] <= U[i - 1] and F[i] > U[i]
        ex = c[i] < L[i]
        j = i + 1 if fill == "next" else i
        if j >= n:
            break
        px = o[j] if fill == "next" else c[i]
        if pos and ex:
            tr.append((ed, idx[j], px / ent - 1 - COST)); pos = 0
        elif not pos and buy and not ex:
            pos, ent, ed = 1, px, idx[j]
    op = (ed, c[-1] / ent - 1) if pos else None
    return tr, op, inmk / max(1, n - 60)


def stats(tr, op, d, a=None):
    r = pd.Series([t[2] for t in tr], index=pd.to_datetime([t[1] for t in tr]))
    if op:
        r = pd.concat([r, pd.Series([op[1]], index=[d.index[-1]])])
    a0 = pd.Timestamp(a) if a else d.index[60]
    r = r[r.index >= a0]
    if not len(r):
        return None
    eq = (1 + r).cumprod(); dd = (eq / eq.cummax() - 1).min() * 100
    yrs = max(0.5, (d.index[-1] - a0).days / 365.25)
    bh = d.Close[d.index >= a0]; bhc = ((bh.iloc[-1] / bh.iloc[0]) ** (1 / yrs) - 1) * 100
    bdd = (bh / bh.cummax() - 1).min() * 100
    w = [x for x in r if x > 0]; l = [x for x in r if x <= 0]
    return dict(n=len(r), win=round(len(w) / len(r) * 100), cagr=round((eq.iloc[-1] ** (1 / yrs) - 1) * 100, 1), dd=round(dd, 1),
                avgw=round(np.mean(w) * 100, 1) if w else 0, avgl=round(np.mean(l) * 100, 1) if l else 0, bh=round(bhc, 1), bdd=round(bdd, 1))


def main():
    d = load()
    w = d.resample("W-FRI").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()
    end = d.index[-1]
    for tf, df in (("daily", d), ("weekly", w)):
        print(f"R| ===== Sensex {tf}: {df.index[60]:%Y-%m-%d} -> {df.index[-1]:%Y-%m-%d} ({len(df)} bars)", flush=True)
        for fill in ("next", "close"):
            tr, op, tim = run(df, fill)
            print(f"R| fill at {'next open' if fill == 'next' else 'signal close'}: in the market {tim * 100:.0f}% of the time" +
                  (f"; OPEN long since {op[0]:%Y-%m-%d} {op[1] * 100:+.1f}%" if op else "; flat now"), flush=True)
            for lab, a in (("last 1y", end - pd.DateOffset(years=1)), ("last 3y", end - pd.DateOffset(years=3)), ("last 5y", end - pd.DateOffset(years=5)),
                           ("last 10y", end - pd.DateOffset(years=10)), ("since 1997", None)):
                S = stats(tr, op, df, a)
                if S:
                    print(f"R|   {lab:10}: CAGR {S['cagr']:+5.1f}% (hold {S['bh']:+5.1f}%)  worst fall {S['dd']:6.1f}% (hold {S['bdd']:6.1f}%)  trades {S['n']:3}  "
                          f"won {S['win']:2}%  avg win {S['avgw']:+.1f}% avg loss {S['avgl']:+.1f}%", flush=True)
            if fill == "next":
                r = pd.Series([t[2] for t in tr], index=pd.to_datetime([t[1] for t in tr]))
                yrs = " ".join(f"{y}:{(np.prod(1 + g) - 1) * 100:+.0f}" for y, g in r.groupby(r.index.year))
                print(f"R|   by year: {yrs}", flush=True)
                if tf == "daily":
                    for t in tr[-12:]:
                        print(f"R|   trade {t[0]:%Y-%m-%d} -> {t[1]:%Y-%m-%d} {t[2] * 100:+.1f}%", flush=True)


if __name__ == "__main__":
    main()
