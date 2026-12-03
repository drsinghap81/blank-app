"""Live check of the shortlisted India baskets (3 Dec 2026, Amritpal: "The baskets you shortlisted can you show today live how they are
performing"). Buy now / near the trigger (<= 5%) / setting up within 15%: each member's move since the scan's last close and today,
the basket now (equal weight, as the line is built) vs its entry or trigger. Yahoo prices (about 1 minute delayed). Prints R| lines."""
import json
import os

import pandas as pd
import yfinance as yf

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
J = json.load(open(os.path.join(ROOT, "data", "scan", "strength_baskets.json")))
VA = ("theme-5str", "ind-5str", "x-theme", "x-ind")
asof = pd.Timestamp(J["asof"])
R = [r for r in J["rows"] if r["variant"] in VA and ((r["state"] == "live" and r.get("buy_now")) or (r["state"] == "wait" and (r.get("gap") or 99) <= 15))]
syms = sorted({m for r in R for m in r["members"][:5]})
d = yf.download([s + ".NS" for s in syms], period="10d", interval="1d", auto_adjust=False, progress=False, group_by="column", threads=True)
i1 = yf.download([s + ".NS" for s in syms], period="1d", interval="1m", auto_adjust=False, progress=False, group_by="column", threads=True)
last, base, prev = {}, {}, {}
for s in syms:
    t = s + ".NS"
    try:
        c = d["Close"][t].dropna()
        base[s] = float(c[c.index <= asof].iloc[-1])
        today = pd.Timestamp.now(tz="Asia/Kolkata").normalize().tz_localize(None)
        prev[s] = float(c[c.index < today].iloc[-1])
        m = i1["Close"][t].dropna()
        last[s] = float(m.iloc[-1]) if len(m) else float(c.iloc[-1])
    except Exception as e:  # noqa: BLE001
        print("R| no price", s, e)
tm = None
try:
    tm = str(i1.index[-1])
except Exception:  # noqa: BLE001
    pass
print(f"R| prices at {tm} (scan close {J['asof']})", flush=True)
for r in R:
    mem = [m for m in r["members"][:5] if m in last and m in base and m in prev]
    if not mem:
        continue
    since = sum(last[m] / base[m] for m in mem) / len(mem); day = sum(last[m] / prev[m] for m in mem) / len(mem)
    now = r["close"] * since
    ref = r.get("entry") if r["state"] == "live" else r.get("trigger")
    lab = "BUY NOW" if r["state"] == "live" else ("NEAR" if (r.get("gap") or 99) <= 5 else "SETTING UP")
    vs = (now / ref - 1) * 100 if ref else None
    print("R| " + json.dumps(dict(group=r["group"], variant=r["variant"], state=lab, system=r.get("system"), line_scan=r["close"], line_now=round(now, 2),
                                  ref=ref, vs_ref_pct=round(vs, 2) if vs is not None else None, today_pct=round((day - 1) * 100, 2),
                                  since_scan_pct=round((since - 1) * 100, 2), stop=r.get("stop"),
                                  members={m: dict(px=round(last[m], 2), today=round((last[m] / prev[m] - 1) * 100, 2)) for m in mem})), flush=True)
