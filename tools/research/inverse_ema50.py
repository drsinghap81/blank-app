"""Do bear ETFs trade above the 50-day EMA, and does buying them there work? (2 Dec 2026, Amritpal: "So bear etfs never trade above 50 ema")
Per ETF since listing: % of days closing above the 50-day EMA, number of crosses above, the longest run above, and a simple system:
buy the next open after a close above the EMA 50 (from below), sell the next open after a close back under it. 0.2% a side."""
import numpy as np
import pandas as pd
import yfinance as yf

L = ["SH", "PSQ", "DOG", "RWM", "SDS", "QID", "SPXU", "SQQQ", "SOXS", "TZA", "BEAR.AX"]
D = yf.download(L, period="max", auto_adjust=True, progress=False, group_by="ticker")
allt = []
for k in L:
    x = D[k].dropna(subset=["Close"]); c = x.Close; o = x.Open; e = c.ewm(span=50, adjust=False).mean()
    ab = c > e; cr = ab & ~ab.shift(1, fill_value=False)
    runs = (ab != ab.shift()).cumsum()[ab]; longest = runs.value_counts().max() if len(runs) else 0
    T = []; i = 51; n = len(c)
    while i < n - 1:
        if cr.iloc[i]:
            en = o.iloc[i + 1]; j = i + 1
            while j < n - 1 and ab.iloc[j]:
                j += 1
            ex = o.iloc[j + 1] if j < n - 1 else c.iloc[-1]
            T.append((c.index[i + 1], ex / en - 1 - 0.004, j - i)); i = j + 1
        else:
            i += 1
    T = pd.DataFrame(T, columns=["d", "ret", "days"]); allt += list(T.ret)
    best = T.nlargest(2, "ret")
    rec = T[T.d >= "2022-01-01"]
    print(f"R| {k:7} since {c.index[0].date()} | above EMA50 {ab.mean() * 100:.0f}% of days, {int(cr.sum())} crosses, longest run {longest} days | "
          f"buy above / sell below: {len(T)} trades, win {(T.ret > 0).mean() * 100:.0f}%, avg {T.ret.mean() * 100:+.1f}%, all {((1 + T.ret).prod() - 1) * 100:+.0f}%, "
          f"avg hold {T.days.mean():.0f} d | best: " + ", ".join(f"{r.d.date()} {r.ret * 100:+.0f}% ({r.days} d)" for r in best.itertuples())
          + f" | 2022+: {len(rec)} trades, all {((1 + rec.ret).prod() - 1) * 100:+.0f}%", flush=True)
a = np.array(allt); print(f"R| POOLED: {len(a)} trades, win {(a > 0).mean() * 100:.0f}%, avg {a.mean() * 100:+.2f}%, median {np.median(a) * 100:+.2f}%", flush=True)
