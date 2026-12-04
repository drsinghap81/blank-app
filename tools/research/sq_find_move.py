"""5 Dec 2026: find the ETH move in Amritpal's chart (~1,660 with the 20 / 200 SMA together, then a drop to ~1,600 within ~1.5 h) on
CoinDCX 5-minute bars of the last 8 days, and show the bot's checks on the bars before the drop."""
import os, sys, time
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "live_server"))
import numpy as np
import crypto_tb as ct, crypto_sq as S
IST = timezone(timedelta(hours=5, minutes=30)); now = int(time.time()); D = ct.DCX(); rows = []
for k in range(5, 0, -1):
    rows += D.candles("B-ETH_USDT", "5", now - k * 2 * 86400, now - (k - 1) * 2 * 86400); time.sleep(0.3)
rows = sorted(set(r for r in rows if r[0] + 300 <= now))
t = [r[0] for r in rows]; o, h, l, c = ([r[k] for r in rows] for k in (1, 2, 3, 4)); C = np.array(c, float)
f = lambda ts: datetime.fromtimestamp(ts, IST).strftime("%d %b %H:%M IST")  # noqa: E731
hits = [i for i in range(230, len(c) - 20) if 1650 <= c[i] <= 1672 and min(c[i + 1:i + 21]) < 1612]
print("R| candidate starts:", [f(t[i]) for i in hits[:20]], flush=True)
if hits:
    a = hits[0]
    for i in range(a - 14, a + 4):
        s20, s200 = C[i - 19:i + 1].mean(), C[i - 199:i + 1].mean(); s200b = C[i - 223:i - 23].mean(); s20b = C[i - 25:i - 5].mean()
        print(f"R| {f(t[i] + 300)} close {c[i]:.2f} | 20 {s20:.2f} 200 {s200:.2f} gap {abs(s20 / s200 - 1) * 100:.2f}% | 200 slope {abs(s200 / s200b - 1) * 100:.2f}% | "
              f"20 slope {abs(s20 / s20b - 1) * 100:.2f}% | {'below both' if c[i] < min(s20, s200) else 'above both' if c[i] > max(s20, s200) else 'between'} | setup? {S.setup_at(o, h, l, c, i)}", flush=True)
