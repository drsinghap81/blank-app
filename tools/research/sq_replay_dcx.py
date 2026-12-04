"""5 Dec 2026 ("why this ETH trade not triggered"): replay the live bot's rules (crypto_sq.Book) on CoinDCX ETH 5-minute bars of the
last 3 days and print every setup / fill, plus the 20/200 gap and flatness around the 04:10 IST drop."""
import os, sys, time
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "live_server"))
import numpy as np
import crypto_tb as ct, crypto_sq as S
IST = timezone(timedelta(hours=5, minutes=30)); now = int(time.time())
D = ct.DCX(); rows = []
for k in range(4, 0, -1):                                   # 8 days in 2-day pieces (the setup needs ~60 h of history first)
    rows += D.candles("B-ETH_USDT", "5", now - k * 2 * 86400, now - (k - 1) * 2 * 86400); time.sleep(0.3)
rows = sorted(set(r for r in rows if r[0] + 300 <= now))
t = [r[0] for r in rows]; o, h, l, c = ([r[k] for r in rows] for k in (1, 2, 3, 4))
B = {k: S.Book(W) for k, W in S.BOOKS.items()}
f = lambda ts: datetime.fromtimestamp(ts, IST).strftime("%d %b %H:%M IST")  # noqa: E731
for i in range(len(c)):
    for k, b in B.items():
        for ev in b.minute(t[i], o[i], h[i], l[i]) + b.bar_close(t[i], o, h, l, c, i):
            print(f"R| {k} {ev[0]} {f(t[i])} {dict((a, ev[1].get(a)) for a in ('side', 'entry', 'stop', 'exit', 'why', 'R') if a in ev[1])}", flush=True)
C = np.array(c, float)
for i in range(len(c)):
    a = datetime(2026, 12, 4, 3, 30, tzinfo=timezone.utc).timestamp(); b = a + 1.75 * 3600
    if i < 230 or not (a <= t[i] <= b):
        continue
    s20, s200 = C[i - 19:i + 1].mean(), C[i - 199:i + 1].mean(); s200b = C[i - 223:i - 23].mean(); s20b = C[i - 25:i - 5].mean()
    print(f"R| {f(t[i] + 300)} close {c[i]:.2f} | 20 SMA {s20:.2f} 200 SMA {s200:.2f} gap {abs(s20 / s200 - 1) * 100:.2f}% (need <= 0.20) | "
          f"200 slope 2h {abs(s200 / s200b - 1) * 100:.2f}% (<= 0.20) | 20 slope 30m {abs(s20 / s20b - 1) * 100:.2f}% (<= 0.10) | "
          f"{'below both' if c[i] < min(s20, s200) else 'above both' if c[i] > max(s20, s200) else 'between'} | setup? {S.setup_at(o, h, l, c, i)}", flush=True)
