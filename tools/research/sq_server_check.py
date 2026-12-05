"""5 Dec 2026: which books does the server's ETH squeeze bot run now (is the 15-minute book deployed)?"""
import os, sys, requests
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import pub_hdr
j = requests.get("https://13-126-118-48.sslip.io/api/public/crypto_sq", headers=pub_hdr.headers(), timeout=30).json()
print("R| start", j.get("start"), "| books", list((j.get("books") or {}).keys()), "| last run", j.get("last_run"), "| error", j.get("last_error"))
for k, b in (j.get("books") or {}).items():
    print("R|", k, "closed", b.get("n"), "R", b.get("rsum"), "pos", bool(b.get("pos")), "pending", len(b.get("pend") or []))
