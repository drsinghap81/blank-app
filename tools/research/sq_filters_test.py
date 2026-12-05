"""6 Dec 2026 (Amritpal, after the ETH short at 20:05 IST on 4 Dec that the live squeeze bot's filters skipped: "try with and without
bandwidth test and 200 sma 0.3% (falling could have aided the decision)").
Live rules = tools/live_server/crypto_sq.py (flat20 <= 0.10%/30m, flat200 <= 0.20%/2h, near <= 0.20%, fresh close beyond both SMAs,
stop-entry past the setup candle within 3 bars, stop at its other end, out when the 20/200 are W apart; BB walk = close beyond the
outer band; band-width test = width in its lowest 20% of 480 bars within the last 10 bars AND rising).
Variants: band-width test on / off; Bollinger walk on / off; 200 SMA flat <= 0.20% (live) / <= 0.30% either way / up to 0.30% only
when it slopes WITH the trade (else 0.20%). Exits at 2% and 6% apart (the live books).
ETH (and BTC for reference), Binance USDT-M 5m 2020 -> last full month, CoinDCX costs 0.075% a side. R| lines: trades a year, avg R,
R a year, worst run, last 12 months, by year. Note: the 4 Dec 20:05 IST candle closed INSIDE the lower band, so only the no-BB
versions with a 0.25%+ 200-SMA allowance would have taken it."""
import os, runpy
import numpy as np, pandas as pd
M = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crypto_sma_squeeze.py"), run_name="lib")
FEE = 0.00075


def rep(sym, d, lab, T):
    if not len(T):
        print(f"R| {sym} {lab}: no trades", flush=True); return
    r = T.R - 2 * FEE / T.riskpct
    yrs = (d.index[-1] - d.index[230]).days / 365.25
    eq = np.cumsum(r.values); dd = (eq - np.maximum.accumulate(np.maximum(eq, 0))).min()
    by = r.groupby(T.t.dt.year).sum(); rec = r[T.t >= d.index[-1] - pd.Timedelta(days=365)]
    print(f"R| {sym} {lab} | {len(T) / yrs:.0f}/yr won {(r > 0).mean() * 100:.0f}% avg {r.mean():+.2f}R | {r.sum() / yrs:+.0f}R/yr | worst run {dd:+.0f}R | "
          f"last 12m {rec.sum():+.0f}R ({len(rec)} tr) | shorts {r[T.side == 'S'].sum() / yrs:+.0f}R/yr | by year {', '.join(f'{y} {v:+.0f}' for y, v in sorted(by.items(), reverse=True))}", flush=True)


V = [("LIVE: walk + band-width, 200 <= 0.20%       ", dict(bb="both")),
     ("walk only (no band-width), 200 <= 0.20%      ", dict(bb="walk")),
     ("walk + band-width, 200 <= 0.30% either way   ", dict(bb="both", F2=0.003)),
     ("walk only, 200 <= 0.30% either way           ", dict(bb="walk", F2=0.003)),
     ("walk + band-width, 200 with trade <= 0.30%   ", dict(bb="both", f2w=0.003)),
     ("walk only, 200 with trade <= 0.30%           ", dict(bb="walk", f2w=0.003)),
     ("no BB tests, 200 <= 0.20%                    ", dict()),
     ("no BB tests, 200 with trade <= 0.30%         ", dict(f2w=0.003)),
     ("no BB tests, 200 <= 0.30% either way         ", dict(F2=0.003))]
for sym in (("ETHUSDT",) if os.environ.get("PILOT") else ("ETHUSDT", "BTCUSDT")):
    d = M["load"](sym, (2026, 1) if os.environ.get("PILOT") else (2020, 1))
    print(f"R| {sym}: {d.index[0].date()} -> {d.index[-1].date()}", flush=True)
    for W in (0.02, 0.06):
        for lab, kw in V:
            kw = dict(kw); F2 = kw.pop("F2", 0.002)
            rep(sym, d, f"out {W * 100:.0f}% apart | {lab}", M["trades"](d, 0.001, F2, 0.002, 0, wide=W, **kw))
