"""Print the Super tab shortlist (tools/super_md.py) as R| lines - quick look before the morning job commits it."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import super_md  # noqa: E402

super_md.main()
J = json.load(open(super_md.OUT)); R = [r for r in J["rows"] if not r.get("nodata")]
for typ in ("etf", "share"):
    L = [r for r in R if (r["type"] == "etf") == (typ == "etf")]
    pos = {r["code"]: i for i, r in enumerate(L, 1)}
    print(f"R| ===== {typ} top 20 of {len(L)}", flush=True)
    for i, r in enumerate(L[:20], 1):
        print(f"R| {i:2} {r['code']:6} score {r['score']} {'MCLOSE ' if r['mclose'] else ''}{'NEAR ' if r['near'] else ''}{'UP30 ' if r['up30'] else ''}"
              f"{'E921 ' if r['e921'] else ''}{'PULSE' + str(r['pulse']) if (r.get('pulse') or 0) >= 60 else ''} r6 {r['r6']} offATH {r['off_ath']} | {r['name'][:40]}", flush=True)
    if typ == "etf":
        for c in ("IVV", "STW", "NDQ", "GOLD", "VGS"):
            r = next(x for x in L if x["code"] == c)
            print(f"R| basket {c}: rank {pos[c]} of {len(L)} score {r['score']} mclose {r['mclose']} near {r['near']} up30 {r['up30']} e921 {r['e921']} r6 {r['r6']} offATH {r['off_ath']}", flush=True)
