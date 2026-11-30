"""Option trader's 5-minute signal traded with REAL BTC / ETH OPTION prices (30 Nov 2026, Amritpal: "We can't assume that, test on 5 mins
options too"). CoinDCX keeps no public option history, so the prices are Deribit's (the main crypto options market; public history API
history.deribit.com): every option trade in the trade's window is downloaded and the bought option is priced from its own trades.
Signals: crypto_optsig_window.trades on Binance 5-minute candles, US-open window (signal bars closing 13:00-18:00 UTC), long + short,
exits LIVE / RSI on the underlying (stop = other end of the signal candle), everything closed by the 19:00 UTC bar ("flat").
Option: LONG -> buy a CALL, SHORT -> buy a PUT; the nearest expiry at least 12 hours after the 19:00 UTC flat (normally tomorrow's 08:00 UTC
daily); strike = the listed one nearest the index price at entry among those that trade in the next hour. Entry price = the first trade of
that option at/after the underlying entry (within 15 min, else the trade is skipped); exit price = the first trade at/after the underlying
exit (within 15 min; else the last trade before it). The LIVE exit's half at 1R sells half the options at the option's price at that time.
Fees: Deribit 0.03% of the underlying, capped at 12.5% of the premium, each side (CoinDCX advertises 0 brokerage but wider spreads).
Result per trade = % of premium paid; a book risking 2% of capital in premium per trade (premium is the most it can lose).
Period: the last 12 months (PILOT: first 40 trades per coin). Prints R| lines."""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crypto_optsig_window as W  # noqa: E402
import scalp_crypto as SC  # noqa: E402

API = "https://history.deribit.com/api/v2/public/get_last_trades_by_currency_and_time"
MON = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}


def opt_trades(cur, t0, t1):
    out = []; start = int(t0.timestamp() * 1000); end = int(t1.timestamp() * 1000)
    for _ in range(40):
        q = urllib.parse.urlencode(dict(currency=cur, kind="option", start_timestamp=start, end_timestamp=end, count=1000, sorting="asc"))
        for k in range(4):
            try:
                j = json.load(urllib.request.urlopen(API + "?" + q, timeout=30))["result"]; break
            except Exception as ex:  # noqa: BLE001
                if k == 3:
                    raise
                time.sleep(2 + k * 3)
        tr = j.get("trades") or []
        out += tr
        if not j.get("has_more") or not tr:
            break
        start = tr[-1]["timestamp"] + 1
        time.sleep(0.12)
    return out


def parse(name):
    c, ex, k, t = name.split("-")
    d = int(ex[:-5]); m = MON[ex[-5:-2]]; y = 2000 + int(ex[-2:])
    return pd.Timestamp(y, m, d, 8), float(k), t


def run(cur, x5):
    end = x5.index[-1]; a = end - pd.DateOffset(years=1)
    res = {}
    for ex in ("LIVE", "RSI"):
        T = W.trades(x5, ex, True, True, True)
        T = T[T.t >= a].reset_index(drop=True)
        if os.environ.get("PILOT"):
            T = T.head(40)
        rows = []; skipped = 0
        for tr in T.itertuples():
            t_in = tr.t; t_out = tr.xt + pd.Timedelta(minutes=5)
            try:
                O = opt_trades(cur, t_in - pd.Timedelta(minutes=1), t_out + pd.Timedelta(minutes=20))
            except Exception as e:  # noqa: BLE001
                print(f"R| {cur} fetch error {str(e)[:80]}", flush=True); skipped += 1; continue
            if not O:
                skipped += 1; continue
            typ = "C" if tr.side > 0 else "P"
            flat = t_in.normalize() + pd.Timedelta(hours=19)
            df = pd.DataFrame(O); df["ts"] = pd.to_datetime(df.timestamp, unit="ms")
            meta = df.instrument_name.map(parse); df["exp"] = [m[0] for m in meta]; df["k"] = [m[1] for m in meta]; df["typ"] = [m[2] for m in meta]
            cand = df[(df.typ == typ) & (df.exp >= flat + pd.Timedelta(hours=12))]
            if not len(cand):
                skipped += 1; continue
            e1 = cand.exp.min(); cand = cand[cand.exp == e1]
            first_hr = cand[cand.ts <= t_in + pd.Timedelta(hours=1)]
            if not len(first_hr):
                skipped += 1; continue
            spot = float(df.index_price.iloc[0])
            ks = first_hr.groupby("k").size(); k = min(ks.index, key=lambda z: abs(z - spot))
            inst = cand[cand.k == k].sort_values("ts")
            ein = inst[(inst.ts >= t_in) & (inst.ts <= t_in + pd.Timedelta(minutes=15))]
            if not len(ein):
                skipped += 1; continue
            pe = float(ein.price.iloc[0]); ipe = float(ein.index_price.iloc[0])          # premium in coin units
            eout = inst[(inst.ts >= t_out) & (inst.ts <= t_out + pd.Timedelta(minutes=15))]
            if len(eout):
                px = float(eout.price.iloc[0])
            else:
                before = inst[inst.ts <= t_out]
                px = float(before.price.iloc[-1])
            fee = lambda p: min(0.0003, 0.125 * p)                                       # noqa: E731
            net = (px - fee(px)) - (pe + fee(pe))
            rows.append(dict(t=t_in, side=tr.side, inst=inst.instrument_name.iloc[0], prem_pct=pe * 100, pnl=net / (pe + fee(pe)),
                             und=tr.g, mins=(t_out - t_in).total_seconds() / 60, spot=ipe))
        R = pd.DataFrame(rows)
        res[ex] = (R, skipped, len(T))
    return res


def report(cur, res):
    for ex, (R, sk, n) in res.items():
        if not len(R):
            print(f"R| {cur} exit {ex}: no priced trades ({sk} skipped of {n})", flush=True); continue
        eq = (1 + 0.02 * R.pnl).cumprod()
        print(f"R| {cur} 5-min US window, exit {ex}: {len(R)} trades priced ({sk} of {n} skipped: no option trade in 15 min) | option P&L per trade "
              f"avg {R.pnl.mean() * 100:+.1f}% of premium, median {R.pnl.median() * 100:+.1f}%, won {(R.pnl > 0).mean() * 100:.0f}% | "
              f"same trades on the coin avg {R.und.mean() * 100:+.2f}% before cost | premium {R.prem_pct.median():.2f}% of spot, held {R.mins.median():.0f} min | "
              f"book risking 2% a trade: {(eq.iloc[-1] - 1) * 100:+.1f}% over 12 months, fall {(eq / eq.cummax() - 1).min() * 100:.1f}%", flush=True)
        for s, nm in ((1, "calls (longs)"), (-1, "puts (shorts)")):
            Z = R[R.side == s]
            if len(Z):
                print(f"R|    {nm}: n {len(Z)} avg {Z.pnl.mean() * 100:+.1f}% won {(Z.pnl > 0).mean() * 100:.0f}%", flush=True)


def main():
    for cur, sym in (("BTC", "BTCUSDT"), ("ETH", "ETHUSDT")):
        x5 = SC.load(sym, "5m", date(2025, 9, 1))
        report(cur, run(cur, x5))


if __name__ == "__main__":
    main()
