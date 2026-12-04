"""5 Dec 2026: check that the live bot's logic (tools/live_server/crypto_sq.py Book) reproduces the backtest engine
(crypto_sma_squeeze.trades(..., wide=W, bb="both")) on Binance ETH 5-minute bars, 2020 -> Nov 2026: each bar is fed as one 'minute'
then closed. Prints matches / mismatches and both books' totals at 0.075% a side."""
import os, runpy, sys
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(os.path.dirname(HERE), "live_server"))
import crypto_sq as S
M = runpy.run_path(os.path.join(HERE, "crypto_sma_squeeze.py"), run_name="lib")
PILOT = bool(os.environ.get("PILOT"))
d = M["load"]("ETHUSDT", (2026, 1) if PILOT else (2020, 1))
t = (d.index.astype("int64") // 10**9).values; o, h, l, c = (d[k].values.astype(float) for k in "ohlc")
for W in (0.02, 0.06):
    T = M["trades"](d, 0.001, 0.002, 0.002, 0, wide=W, bb="both")
    B = S.Book(W)
    for i in range(len(c)):
        B.minute(int(t[i]), o[i], h[i], l[i], True)
        B.bar_close(int(t[i]), o, h, l, c, i)
    L = B.d["trades"] if len(B.d["trades"]) < S.TRADES_KEEP else None
    S.TRADES_KEEP = 10**9
    B = S.Book(W); B.d["trades"] = []
    for i in range(len(c)):
        B.minute(int(t[i]), o[i], h[i], l[i], True)
        B.bar_close(int(t[i]), o, h, l, c, i)
    L = B.d["trades"]
    eng = {(int(x.t.timestamp()) + 300, x.side): x.R for x in T.itertuples()}
    bot = {}
    for x in L:
        st = x["ets"]  # fill minute; map to the setup bar via setup_t is text, so match on side and nearest setup within 3 bars
        bot[(x["ets"], 1 if x["side"] == "BUY" else -1)] = x
    m = 0; diff = []
    ek = sorted(eng)
    for (ets, s), x in bot.items():
        cand = [k for k in ek if k[1] == ("L" if s > 0 else "S") and k[0] <= ets < k[0] + 3 * 300 + 1]
        if cand:
            m += 1
            rg = (x["exit"] / x["entry"] - 1) * s / abs(x["entry"] - x["stop"]) * x["entry"]
            if abs(rg - eng[cand[-1]]) > 0.15: diff.append((x["entry_t"], round(rg, 2), round(eng[cand[-1]], 2)))
    r_bot = np.array([(x["exit"] / x["entry"] - 1) * (1 if x["side"] == "BUY" else -1) / (abs(x["entry"] - x["stop"]) / x["entry"]) - 2 * 0.00075 / (abs(x["entry"] - x["stop"]) / x["entry"]) for x in L])
    r_eng = T.R.values - 2 * 0.00075 / T.riskpct.values
    print(f"R| W {W * 100:g}%: engine {len(T)} trades avg {r_eng.mean():+.3f}R sum {r_eng.sum():+.0f}R | bot {len(L)} trades avg {r_bot.mean():+.3f}R sum {r_bot.sum():+.0f}R "
          f"| matched {m} | R differs > 0.15 on {len(diff)}: {diff[:8]}", flush=True)
    print(f"R| W {W * 100:g}%: bot paper equity Rs {B.d['equity']:,.0f} from Rs {S.CAP:,.0f} (risk {S.RISK * 100}%/trade, compounded, 0.15% round trip)", flush=True)
