"""5 Dec 2026: read the live server's ETH squeeze paper book (public endpoint, no account data)."""
import json, urllib.request
for u in ("health", "public/crypto_sq"):
    try:
        j = json.load(urllib.request.urlopen(f"https://13-126-118-48.sslip.io/api/{u}", timeout=30))
    except Exception as ex:  # noqa: BLE001
        print("R|", u, "error", ex); continue
    if u == "health":
        print("R| health", json.dumps({k: j.get(k) for k in ("ist", "version", "uptime")})); continue
    print("R| start", j.get("start"), "| last_run", j.get("last_run"), "| last_error", j.get("last_error"), "| price", j.get("price"), "| gap", j.get("gap_pct"))
    for k, b in (j.get("books") or {}).items():
        print("R| book", k, "pos", json.dumps(b.get("pos")), "| pend", json.dumps(b.get("pend")), "| trades", b.get("n"), "| setups", json.dumps((b.get("setups") or [])[:5]))
    for n in j.get("notes") or []:
        print("R| note", n)
