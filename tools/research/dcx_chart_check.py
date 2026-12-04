"""5 Dec 2026 ("It show no chart in any strategy"): run the server's CoinDCX chart fetch (app.auto_chart's dcx branch) for 1D / 240 / 60 / 5
windows like the app asks for, and print how many candles land in each trade window."""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "live_server"))
import crypto_tb as ct
d = ct.DCX(); now = int(time.time())
for res, back, fwd in (("1D", 120 * 86400, 20 * 86400), ("240", 40 * 86400, 6 * 86400), ("60", 86400, 3600), ("5", 8 * 3600, 7200)):
    ent = now - 3 * 86400; t0 = ent - back; t1 = min(ent + 86400 + fwd, now)
    warm = {"1D": 260 * 86400, "240": 45 * 86400, "60": 12 * 86400, "5": 86400}.get(res, 0); t0 -= warm
    step = {"1D": 86400, "240": 14400, "60": 3600}.get(res, 300)
    a = max(t0 - 60 * step, now - 700 * 86400); rows = []; r2 = "60" if res == "240" else res; k = a; calls = 0
    while k < t1 + 20 * step:
        b = min(k + (400 if r2 == "1D" else 2 if r2 in ("1", "5") else 20) * 86400, now)
        try:
            got = d.candles("B-ETH_USDT", r2, k, b)
        except Exception as ex:  # noqa: BLE001
            print(f"R| {res}: error {ex}", flush=True); got = []
        rows += got; calls += 1; k = b + 1
        if b >= now: break
    rows = sorted(set(rows))
    inwin = [r for r in rows if ent - back <= r[0] <= t1]
    print(f"R| res {res}: {calls} calls, {len(rows)} candles from {time.strftime('%d %b %Y', time.gmtime(rows[0][0])) if rows else '-'} "
          f"to {time.strftime('%d %b %H:%M', time.gmtime(rows[-1][0])) if rows else '-'}; {len(inwin)} in the shown window", flush=True)
