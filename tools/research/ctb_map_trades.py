"""Trade lists for the crypto Top Bottom map (29 Nov 2026): the server bot replayed minute by minute (live rules and 2% min turn). Was: crypto stop widths on REAL minute data (29 Nov 2026, Amritpal: "btc and eth have longer wicks can take out stops easily is 1 percent ok").
The server bot (tools/live_server/crypto_tb.py) replayed minute by minute over the last DAYS days of CoinDCX futures 1-minute candles,
once per rule set (entry-day stop / max stop / breakeven %), starting flat. Cost 0.15% a round trip. Prints R| lines."""
import bisect
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__)); T0 = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(T0, "live_server")); sys.path.insert(0, T0)
import crypto_tb as ct  # noqa: E402

DAYS = int(os.environ.get("DAYS", "1100"))
SETS = [(1, 2, 2), (1.5, 2, 2), (2, 2, 2), (1.5, 3, 3), (2, 3, 3), (3, 3, 3), (2, 4, 4), (3, 6, 6)]
real = ct.DCX("/nonexistent")
NOW = int(time.time()); DAY0 = (NOW // 86400 - DAYS) * 86400
_rt, _now = time.time, ct.utcnow


class Fake:
    def __init__(self):
        self.d, self.m = {}, {}

    def load(self, pair):
        self.d[pair] = real.candles(pair, "1D", NOW - 1900 * 86400, NOW)
        rows = []
        for t in range(DAY0, NOW, 86400):
            for k in range(4):
                try:
                    rows += real.candles(pair, "1", t, min(t + 86400 - 60, NOW)); break
                except Exception:  # noqa: BLE001
                    time.sleep(3)
        self.m[pair] = sorted(set(rows))
        days = sorted({r[0] // 86400 for r in self.m[pair]})
        print(f"R| {pair}: {len(self.m[pair])} minute candles, {len(days)} days with data, first {datetime.fromtimestamp(self.m[pair][0][0], timezone.utc):%Y-%m-%d}", flush=True)

    def candles(self, pair, res, t0, t1):
        if res == "1D":
            return [r for r in self.d[pair] if t0 <= r[0] <= t1]
        L = self.m[pair]; i = bisect.bisect_left(L, (int(t0),)); out = []
        while i < len(L) and L[i][0] <= t1:
            out.append(L[i]); i += 1
        return out

    def usdtinr(self):
        return 90.0

    def has_keys(self):
        return False


ct.TRADES_KEEP = 100000
F = Fake()
for p in ct.PAIRS.values():
    F.load(p)
OUTJ = {}
for lab, sw in (("live", 0.0), ("mt2", 2.0)):
    for coin, pair in ct.PAIRS.items():
        first = (F.m[pair][0][0] // 86400 + 1) * 86400
        ct.SWING = sw
        clock = {"t": first + 30}
        ct.time.time = lambda: clock["t"]
        ct.utcnow = lambda: datetime.fromtimestamp(clock["t"], timezone.utc)
        save = dict(ct.PAIRS); ct.PAIRS.clear(); ct.PAIRS[coin] = pair
        job = ct.CryptoTB(tempfile.mkdtemp(), dcx=F)
        while clock["t"] < NOW - 120:
            clock["t"] = min(clock["t"] + 3600, NOW - 120); job.run_once()
            if job.last_error:
                print("R| error", job.last_error, flush=True); break
        ct.time.time = _rt; ct.PAIRS.clear(); ct.PAIRS.update(save)
        bk = job.st["books"][f"{coin}:both"]
        tr = [dict(ed=t["entry_day"], s=t["side"][0], e=t["entry"], xd=t["exit_day"], x=t["exit"], why=t["why_out"], sig=t["why"], pct=t["pct"]) for t in bk["trades"]]
        if bk["pos"]:
            tr.append(dict(ed=bk["entry_day"], s="B" if bk["pos"] > 0 else "S", e=bk["entry"], xd=None, x=None, why="open", sig=(bk["open_trade"] or {}).get("why", ""), pct=None))
        OUTJ[f"{coin}_{lab}"] = dict(first=datetime.fromtimestamp(first, timezone.utc).strftime("%Y-%m-%d"), trades=tr)
        cl = [t for t in tr if t["pct"] is not None]; eq = 1.0
        for t in cl:
            eq *= 1 + t["pct"] / 100
        print(f"R| {coin} {lab}: {len(cl)} trades from {OUTJ[f'{coin}_{lab}']['first']}, won {sum(1 for t in cl if t['pct'] > 0)}, compounded {(eq - 1) * 100:+.1f}%", flush=True)
s = json.dumps(OUTJ, separators=(",", ":"))
for k in range(0, len(s), 20000):
    print("R|J " + s[k:k + 20000], flush=True)
print("R|END", flush=True)
