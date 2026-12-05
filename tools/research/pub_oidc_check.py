"""5 Dec 2026: pilot - can a GitHub job get its signed token and does it check out the way the server checks it?"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import subprocess
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "PyJWT[crypto]"], check=False)
import pub_hdr
h = pub_hdr.headers()
print("R| header", "Authorization" in h)
if "Authorization" in h:
    import jwt
    tok = h["Authorization"][7:]
    k = jwt.PyJWKClient("https://token.actions.githubusercontent.com/.well-known/jwks").get_signing_key_from_jwt(tok).key
    c = jwt.decode(tok, k, algorithms=["RS256"], audience="trenddesk", issuer="https://token.actions.githubusercontent.com")
    print("R| verified repo", c.get("repository"), "workflow", c.get("workflow"))
import requests
r = requests.get("https://13-126-118-48.sslip.io/api/public/crypto_sq", headers=h, timeout=30)
print("R| server answers", r.status_code)

for e in ("crypto_sq", "opt_paper", "chart_diag"):
    print("R| without key", e, requests.get("https://13-126-118-48.sslip.io/api/public/" + e, timeout=30).status_code,
          "| with job token", requests.get("https://13-126-118-48.sslip.io/api/public/" + e, headers=h, timeout=30).status_code)
