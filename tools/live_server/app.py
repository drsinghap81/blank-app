"""Live trading server (runs on your AWS box, holds the broker keys).

  GET  /api/health            -> status, mode (DRY RUN / LIVE), plan date
  POST /api/login {password}  -> {token}  (12-hour token for the phone app)
  GET  /api/account           -> Angel funds / holdings / positions (+ moomoo read-only if enabled)
  GET  /api/plan              -> today's trade plan sized with your capital, cash, holdings and free slots
  POST /api/order {id, qty, confirm}  -> places ONE order for a plan row after you tapped Send and confirmed
  GET  /api/orders            -> today's orders (Angel order book + this server's log)
  POST /api/mode {live, password, confirm} -> dry run (one tap) / live (password + type LIVE); stored in DATA_DIR/mode.json

Guards on every order: the server must be in LIVE mode (default: dry run - shows the exact order, sends nothing);
the row must be in today's plan (no free-form orders); quantity <= the plan size; order value <= MAX_ORDER_VALUE and 20% of
capital and the cash available; MAX_ORDERS_DAY a day; each plan row once a day; sells only up to the quantity you hold;
`confirm` must equal "<SIDE> <QTY> <SYMBOL>". Every request and order is logged to DATA_DIR/orders.jsonl.
Run: uvicorn app:app --host 127.0.0.1 --port 8000  (behind Caddy for HTTPS; see deploy/setup.sh)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone

import requests
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from brokers import ET_TZ, AngelEquity, MockBroker, MockMoomoo, MoomooTrade, amo_window, ist_now, market_open

# systemd's EnvironmentFile keeps inline "# comments" as part of the value, so strip them here
ENV = {k: re.sub(r"\s+#.*$", "", v).strip() for k, v in os.environ.items()}
DATA = ENV.get("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "var"))
os.makedirs(DATA, exist_ok=True)
LIVE_DEFAULT = ENV.get("LIVE_ORDERS", "0") == "1"   # used until the app's switch is first touched
ALLOW_APP_LIVE = ENV.get("ALLOW_APP_LIVE", "1") == "1"  # 0 = the app can only switch to dry run
PLAN_URL = ENV.get("PLAN_URL", "https://raw.githubusercontent.com/drsinghap81/blank-app/main/data/scan/trade_plan.json")
CAPITAL = float(ENV.get("CAPITAL", "0") or 0)            # 0 -> use Angel's net value
# Portfolio guard (ATH system 2017-26): lowering risk beat every drawdown rule (size cuts, hard portfolio stop-loss).
# So you set a DRAWDOWN BUDGET and the risk per trade follows from a Monte Carlo of the system (95% of paths stay
# within the budget; about budget / 30). The guard warns at 75% and 100% of the budget (it does not sell or block:
# hard stops lowered returns), and pauses new buys for PAUSE_DAYS after STREAK losing exits in a row.
DD_BUDGET = float(ENV.get("DD_BUDGET_PCT", "15")) / 100
# Monte Carlo (6 Nov 2026; ATH system 2017-26, 5 fill orders x 400 block-bootstrap 10-year paths, 13-week blocks):
# risk per trade % -> max drawdown % that 95% of paths stayed within. Risk = the level whose 95% drawdown = your budget.
MC95 = [(0.0, 0.0), (0.25, 8.6), (0.5, 16.4), (0.75, 23.3), (1.0, 28.9), (1.25, 33.4), (1.5, 38.5)]


def risk_for_budget(b_pct):
    for (r0, d0), (r1, d1) in zip(MC95, MC95[1:]):
        if b_pct <= d1:
            return (r0 + (r1 - r0) * (b_pct - d0) / (d1 - d0)) / 100
    return MC95[-1][0] / 100


RISK = float(ENV["RISK_PCT"]) / 100 if ENV.get("RISK_PCT") else risk_for_budget(DD_BUDGET * 100)
MAX_POS_PCT = float(ENV.get("MAX_POS_PCT", "10")) / 100     # 10%: caps a one-stock gap shock (cost ~0.3%/yr)
STREAK, PAUSE_DAYS = int(ENV.get("STREAK", "5")), int(ENV.get("PAUSE_DAYS", "14"))
MAX_POSITIONS = max(13, int(ENV.get("MAX_POSITIONS", "13")))   # 6 Dec: an older MAX_POSITIONS=10 in .env must not undo the 13   # 6 Dec 2026 (Amritpal: "Since we have reduced risk the positions can be more than 10"): 13 x 0.75% = the old 10 x 1% total risk
# "Pick N" (8 Nov 2026): you choose how many positions the system book holds (3-10). Risk per trade then rises so the total
# initial risk stays at 10 x the guard risk, never above MAX_RISK_PCT (1%). Slots test, ATH 2017-26, 10% cap:
# 5 x 1% = 11.7% CAGR / -12.5% max DD vs 10 x 0.5% = 9.0% / -10.7% (fewer, larger positions did slightly better per unit DD).
MAX_RISK = float(ENV.get("MAX_RISK_PCT", "1")) / 100


def _picks_cfg() -> dict:
    try:
        return json.load(open(os.path.join(DATA, "picks.json")))
    except Exception:  # noqa: BLE001
        return {}


def picks() -> int:
    try:
        return max(3, min(MAX_POSITIONS, int(_picks_cfg()["n"])))
    except Exception:  # noqa: BLE001
        return MAX_POSITIONS


# Swing sleeve (8 Nov 2026): 9/21 trades run on the cash ATH isn't using, keeping SWING_RESERVE of capital free for new
# ATH breakouts (as in the backtest: ATH + 9/21 on idle cash 30.8%/yr, -24% at 1% each). Own risk (default = the guard
# risk, max MAX_RISK) and own slot count.
SWING_RESERVE = float(ENV.get("SWING_RESERVE_PCT", "15")) / 100
SWING_MAX = max(13, int(ENV.get("SWING_MAX", "13")))         # 6 Dec 2026: 13 at 0.75% (was 10 at 1%)


def swing_risk() -> float:
    try:
        return max(0.0025, min(MAX_RISK, float(_picks_cfg()["swing_risk"]) / 100))
    except Exception:  # noqa: BLE001
        return RISK


# Systems as buckets (9 Nov 2026): each may hold at most alloc% of capital; all share one cash pool (Momentum first,
# swing buckets keep SWING_RESERVE in cash). NSE 2017-26 one-account test: Momentum <= 60% + Trend 9/21 <= 40% 23.1%/yr,
# worst fall -21.4%, vs Momentum alone 17.3%, -16.8%. Top Bottom runs on pledge margin (its own bot), not this cash.
BUCKETS = {"mom": 100, "tf": 100, "t9": 0, "rt": 0, "pt": 0, "vcp": 0, "my": 0, "s1": 0, "wc": 0, "tb": 100, "pr": 0, "fl": 0, "gd": 0,
           "wk": 0, "dc": 0, "l2": 0, "etf": 0, "tl": 0, "fr": 0}   # 6 Dec 2026: etf = India ETFs on the monthly ATH rules (Auto tick, off = your call)   # 5 Dec 2026: Weekly cup / Daily cup / 2nd landing - paper (0% = your call only) until ticked live   # optimised 9 Nov (trade_plan.buckets); pr = Pulse rotation trial (22 Nov, starts at 0%); fl / gd = Flags / Gold (26 Nov, start at 0%)
PR_N = 10          # Pulse rotation: equal weight, your % / 10 a stock
FR_ON_PCT = 10.0   # 13 Dec 2026: Factor rotation (one index ETF) - Go live sets 10% of capital; change it in Systems & allocation
ALLOC_V = 3         # 24 Nov 2026 (Amritpal: "Remove capital split"): no caps on Momentum / Trend 9/21; older saved splits are dropped
SYS_BUCKET = {"Factor rotation": "fr", "Weekly trendline": "tl", "ETF ATH": "etf", "Weekly cup": "wk", "Daily cup": "dc", "2nd landing": "l2", "Monthly ATH": "mom", "Trend 9/21": "tf", "9/21 trend": "t9", "Breakout retest": "rt", "Bottom pattern": "pt", "VCP": "vcp", "My pick": "my", "Pulse rotation": "pr", "Flag breakout": "fl", "Gold": "gd"}
GOLD_SYM = ENV.get("GOLD_SYM", "GOLDBEES")
GOLD_BAND = 0.85     # 26 Nov 2026: the Gold sleeve is topped up when it is under 85% of its target (your % of capital)
STOP_KINDS = ("ATH_STOP", "TF_STOP", "VCP_STOP", "PAT_STOP", "ADD_STOP", "WK_STOP", "DC_STOP")   # buy-stop rows (stop-limit day orders); PAT_STOP 25 Nov 2026; ADD_STOP 2 Dec 2026


def alloc() -> dict:
    a = dict(BUCKETS)
    try:
        cfg = _picks_cfg()
        if cfg.get("alloc_v") == ALLOC_V:          # settings saved before the 9 Nov optimisation are dropped
            a.update({k: float(v) for k, v in (cfg.get("alloc") or {}).items() if k in BUCKETS})
    except Exception:  # noqa: BLE001
        pass
    return a


def risk_now() -> float:
    r = _picks_cfg().get("risk")              # 5 Dec 2026: Momentum risk set in the app (picks.json); else the drawdown-budget rule
    if r is not None:
        return max(0.0025, min(MAX_RISK, float(r) / 100))
    return min(MAX_RISK, RISK * 10 / picks())        # total risk at entry = 10 x the guard risk (the drawdown-budget rule)


def _slots_once():
    """6 Dec 2026: one time, a Momentum book left at the old maximum (10, or never set) moves to 13 positions. A smaller choice stays."""
    p = os.path.join(DATA, "picks.json")
    try:
        cfg = _picks_cfg()
        if cfg.get("slots_v") == 2:
            return
        if int(cfg.get("n") or 10) >= 10:
            cfg["n"] = MAX_POSITIONS
        cfg["slots_v"] = 2                       # v2: re-run once - v1 ran while .env still capped the book at 10
        os.makedirs(DATA, exist_ok=True); json.dump(cfg, open(p, "w"))
    except Exception:  # noqa: BLE001
        pass


def _risk_cap_once():
    """5 Dec 2026 (Amritpal: total open risk within ~15% -> "Yes" to 0.75% for NEW stock-system entries): one-time cap of Momentum
    and Trend 9/21 risk at 0.75% a trade. Never raises a lower setting; open holdings keep their size (sizing applies at entry)."""
    p = os.path.join(DATA, "picks.json")
    try:
        cfg = _picks_cfg()
        if cfg.get("risk_v") == 1:
            return
        cfg["risk"] = round(min(0.75, risk_now() * 100), 3)
        cfg["swing_risk"] = round(min(0.75, swing_risk() * 100), 3)
        cfg["risk_v"] = 1
        os.makedirs(DATA, exist_ok=True); json.dump(cfg, open(p, "w"))
    except Exception:  # noqa: BLE001
        pass
MAX_ORDER_VALUE = float(ENV.get("MAX_ORDER_VALUE", "300000"))
MAX_ORDERS_DAY = int(ENV.get("MAX_ORDERS_DAY", "10"))
# protective stop on Angel (GTT) after each filled buy. 9/21: at the plan stop (as backtested, intraday 5-day-low stop).
# ATH: a safety net ATH_NET_PCT below the plan stop - the system itself exits on a WEEKLY close below the 30-week SMA;
# a stop at the SMA would have hit 15% of trades (-5.5% each, most recovered); 15% below it hits ~1% (cost ~0.16%/trade).
PROTECT = ENV.get("PROTECT_STOPS", "1") == "1"
ATH_NET_PCT = float(ENV.get("ATH_NET_PCT", "15")) / 100
GTT_LIMIT_GAP = float(ENV.get("GTT_LIMIT_GAP_PCT", "5")) / 100
MY_TARGET_R = float(ENV.get("MY_TARGET_R", "2"))      # 11 Nov 2026: default target for your own picks = 2 x (entry - stop) above entry     # limit this far below the trigger so a fast fall still fills
TOKEN_SECRET = ENV.get("TOKEN_SECRET", "")
PW_HASH = ENV.get("APP_PASSWORD_HASH", "")               # scrypt$<salt hex>$<hash hex>  (make with: python app.py hash)

broker = MockBroker() if ENV.get("MOCK_BROKER") == "1" else AngelEquity(ENV, DATA)
moomoo = MockMoomoo() if ENV.get("MOCK_BROKER") == "1" else MoomooTrade(ENV)
try:   # 25 Nov 2026: the paper / real choice made in the app (var/mm_env.json) overrides MOOMOO_ENV in .env
    moomoo.env_name = "REAL" if json.load(open(os.path.join(DATA, "mm_env.json")))["env"] == "REAL" else "SIMULATE"
except Exception:  # noqa: BLE001
    pass
app = FastAPI(title="Trend Desk live server")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in ENV.get("ALLOW_ORIGIN", "https://drsinghap81.github.io").split(",")],
                   allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])


def is_live() -> bool:
    """Live/dry switch: var/mode.json (set from the app) overrides LIVE_ORDERS in .env."""
    try:
        return bool(json.load(open(os.path.join(DATA, "mode.json")))["live"])
    except Exception:  # noqa: BLE001
        return LIVE_DEFAULT


def set_live(on: bool):
    os.makedirs(DATA, exist_ok=True)
    json.dump(dict(live=bool(on), at=time.time()), open(os.path.join(DATA, "mode.json"), "w"))


def log(kind, **kw):
    with open(os.path.join(DATA, "orders.jsonl"), "a") as f:
        f.write(json.dumps(dict(t=datetime.now(timezone.utc).isoformat(timespec="seconds"), kind=kind, **kw), default=str) + "\n")


def today_log():
    p = os.path.join(DATA, "orders.jsonl"); d = ist_now().date().isoformat(); out = []
    if os.path.exists(p):
        for ln in open(p):
            try:
                r = json.loads(ln)
            except Exception:  # noqa: BLE001
                continue
            if r.get("kind") in ("order", "dry", "sip") and r.get("ist_date") == d:
                out.append(r)
    return out


# ------------------------------------------------------------------ auth
def make_hash(pw: str) -> str:
    salt = os.urandom(16)
    return "scrypt$" + salt.hex() + "$" + hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1).hex()


def check_pw(pw: str) -> bool:
    try:
        _, salt, h = PW_HASH.split("$")
        return hmac.compare_digest(hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex(), h)
    except Exception:  # noqa: BLE001
        return False


def sign(exp: int) -> str:
    msg = str(exp).encode()
    return base64.urlsafe_b64encode(msg + b"." + hmac.new(TOKEN_SECRET.encode(), msg, hashlib.sha256).digest()).decode()


def auth(authorization: str = Header(default="")):
    try:
        raw = base64.urlsafe_b64decode(authorization.replace("Bearer ", "").encode())
        msg, mac = raw.split(b".", 1)
        ok = hmac.compare_digest(mac, hmac.new(TOKEN_SECRET.encode(), msg, hashlib.sha256).digest()) and int(msg) > time.time()
    except Exception:  # noqa: BLE001
        ok = False
    if not ok or not TOKEN_SECRET:
        raise HTTPException(401, "log in again")
    return True


PUB_ENV = "/opt/trenddesk/.env"


def _pub_key():
    """5 Dec 2026 (Amritpal: "Keep my strategies here only"): key for the /api/public/* links, set by deploy/pub_key.sh.
    Read from the server's .env on every call (no restart needed); until a key is set the links stay open as before."""
    try:
        for ln in open(PUB_ENV):
            if ln.startswith("PUB_KEY="):
                return ln.split("=", 1)[1].strip().strip("'\"")
    except Exception:  # noqa: BLE001
        pass
    return ENV.get("PUB_KEY", "")


GH_ISS = "https://token.actions.githubusercontent.com"
GH_REPO = "drsinghap81/blank-app"
GH_REPOS = {GH_REPO.lower(), "drsinghap81/edge-scout"}      # 15 Dec 2026: his private research repo may post paper books too
_JWKS = []


def _gh_job_ok(tok):
    """a GitHub Actions OIDC token for this repo (audience "trenddesk"): signature, issuer, audience, expiry, repository."""
    try:
        import jwt
        if not _JWKS:
            _JWKS.append(jwt.PyJWKClient(GH_ISS + "/.well-known/jwks"))
        key = _JWKS[0].get_signing_key_from_jwt(tok).key
        c = jwt.decode(tok, key, algorithms=["RS256"], audience="trenddesk", issuer=GH_ISS)
        return str(c.get("repository") or "").lower() in GH_REPOS
    except Exception:  # noqa: BLE001
        return False


def pub_auth(x_pub_key: str = Header(default=""), authorization: str = Header(default="")):
    """5 Dec 2026: the /api/public/* links answer only this repo's GitHub jobs (GitHub's signed job token - no stored
    secret) or the PUB_KEY from deploy/pub_key.sh. PUB_OPEN=1 in the .env opens them again."""
    if ENV.get("PUB_OPEN") == "1":
        return True
    k = _pub_key()
    if k and x_pub_key and hmac.compare_digest(x_pub_key.encode(), k.encode()):
        return True
    if authorization.startswith("Bearer ") and _gh_job_ok(authorization[7:]):
        return True
    raise HTTPException(403, "not allowed")

FAILS = {}


class Login(BaseModel):
    password: str


@app.post("/api/login")
def login(body: Login, request: Request):
    ip = request.client.host if request.client else "?"
    n, t0 = FAILS.get(ip, (0, 0))
    if n >= 5 and time.time() - t0 < 900:
        raise HTTPException(429, "too many attempts, wait 15 minutes")
    if not PW_HASH or not TOKEN_SECRET or not check_pw(body.password):
        FAILS[ip] = (n + 1, time.time()); log("login_fail", ip=ip)
        raise HTTPException(401, "wrong password")
    FAILS.pop(ip, None); log("login", ip=ip)
    return dict(token=sign(int(time.time()) + 12 * 3600), live=is_live())


class Mode(BaseModel):
    live: bool
    password: str = ""
    confirm: str = ""


class Picks(BaseModel):
    n: int | None = None
    swing_risk: float | None = None
    capital: float | None = None     # trading capital set in the app; 0 = use the account value; never above the account value
    risk: float | None = None        # 5 Dec 2026: Momentum risk per trade % (0.25-1); None = keep
    alloc: dict | None = None        # bucket -> max % of capital it may hold (Live "Systems & allocation")
    idx_gate: bool | str | None = None   # 26 Nov 2026: Momentum gate - "off", "trend" (Nifty 500 + size index trend) or "rsi60" (weekly RSI >= 60: market, size, sector)


def gate_mode(v) -> str:
    """26 Nov 2026: the Momentum index gate mode. True (the first version's tick box) = "trend"."""
    if v is True:
        return "trend"
    v = str(v or "off").lower()
    return v if v in ("trend", "rsi60") else "off"


@app.post("/api/picks")
def set_picks(body: Picks, _=Depends(auth)):
    """How many positions the system book holds (3-13); risk per trade follows (see risk_now)."""
    cfg = _picks_cfg()
    n = picks() if body.n is None else max(3, min(MAX_POSITIONS, int(body.n)))
    sr = cfg.get("swing_risk") if body.swing_risk is None else max(0.25, min(MAX_RISK * 100, float(body.swing_risk)))
    capv = cfg.get("capital") if body.capital is None else max(0.0, float(body.capital))
    al = dict(cfg.get("alloc") or {}) if cfg.get("alloc_v") == ALLOC_V else {}
    for k, v in (body.alloc or {}).items():
        if k in BUCKETS:
            al[k] = max(0.0, min(100.0, float(v)))
    ig = gate_mode(cfg.get("idx_gate")) if body.idx_gate is None else gate_mode(body.idx_gate)
    rk = cfg.get("risk") if body.risk is None else max(0.25, min(MAX_RISK * 100, float(body.risk)))
    json.dump(dict(n=n, swing_risk=sr, risk=rk, risk_v=cfg.get("risk_v"), slots_v=cfg.get("slots_v"), capital=capv, alloc=al, alloc_v=ALLOC_V, idx_gate=ig, at=time.time()),
              open(os.path.join(DATA, "picks.json"), "w"))
    log("picks", n=n, swing_risk=sr, capital=capv, alloc=al, idx_gate=ig)
    return dict(picks=n, risk_pct=round(risk_now() * 100, 2), swing_risk_pct=round(swing_risk() * 100, 2), capital=capv, alloc=alloc(), idx_gate=ig)


@app.post("/api/mode")
def mode(body: Mode, request: Request, _=Depends(auth)):
    """Dry run: one tap. Live: needs the app password again and the word LIVE typed."""
    if body.live:
        if not ALLOW_APP_LIVE:
            raise HTTPException(403, "switching to live from the app is turned off on the server (ALLOW_APP_LIVE=0)")
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "LIVE":
            raise HTTPException(400, 'type LIVE to confirm')
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); log("mode_fail", ip=ip)
            raise HTTPException(401, "wrong password")
        FAILS.pop(ip, None)
    set_live(body.live); log("mode", live=body.live)
    return dict(ok=True, mode="LIVE" if body.live else "DRY RUN")


@app.get("/dl/{key}")
def one_time_download(key: str):
    """one-time link created by fetch_candles.py (2 hours, single use) - market data only, no account data."""
    from fastapi.responses import FileResponse
    f = os.path.join(DATA, "dl.json")
    try:
        d = json.load(open(f))
    except Exception:  # noqa: BLE001
        raise HTTPException(404, "no download")
    if not hmac.compare_digest(str(d.get("key")), key) or time.time() > d.get("until", 0):
        raise HTTPException(404, "no download")
    os.remove(f)
    return FileResponse(os.path.join(DATA, os.path.basename(d["file"])), filename=os.path.basename(d["file"]))


_HB = {"start": time.time(), "loop": time.time(), "tb": time.time()}     # 11 Nov 2026: heartbeats for the watchdog


@app.get("/api/health")
def health():
    """Never touches Angel or the disk-heavy parts: the watchdog calls it every minute (10 s limit)."""
    now = time.time(); up = {}
    try:
        up = json.load(open(os.path.join(DATA, "update_status.json")))
    except Exception:  # noqa: BLE001
        pass
    try:
        la = os.getloadavg()[0]
        mem = {k: int(v.split()[0]) for k, v in (ln.split(":", 1) for ln in open("/proc/meminfo")) if k in ("MemTotal", "MemAvailable")}
    except Exception:  # noqa: BLE001
        la, mem = None, {}
    return dict(ok=True, mode="LIVE" if is_live() else "DRY RUN", market_open=market_open(), amo=amo_window(), ist=ist_now().isoformat(timespec="minutes"),
                uptime=int(now - _HB["start"]), loop_age=int(now - _HB["loop"]), tb_age=int(now - _HB["tb"]),
                version=up.get("version"), latest=up.get("latest"), update_waiting=bool(up.get("waiting")), load=la,
                mem_mb=round(mem.get("MemTotal", 0) / 1024), mem_free_mb=round(mem.get("MemAvailable", 0) / 1024), plan_ms=_HB.get("plan_ms"))


class Admin(BaseModel):
    action: str
    password: str = ""
    confirm: str = ""


@app.post("/api/admin")
def admin(body: Admin, request: Request, _=Depends(auth)):
    """App buttons (Settings -> Server): 'update' = pull the latest code now (even in market hours) and restart;
    'restart' = restart the app server; 'tbrestart' = restart the Top Bottom bots (23 Nov 2026: a fresh start re-checks Angel, so a
    position squared off by hand is noticed). Needs the app password + typing the action's name. The root watchdog acts within a minute."""
    act = body.action.lower()
    if act not in ("update", "restart", "tbrestart", "tbstocks", "tbmcx"):
        raise HTTPException(400, "unknown action")
    ip = request.client.host if request.client else "?"
    n, t0 = FAILS.get(ip, (0, 0))
    if n >= 5 and time.time() - t0 < 900:
        raise HTTPException(429, "too many attempts, wait 15 minutes")
    if body.confirm.strip().upper() != act.upper():
        raise HTTPException(400, f"type {act.upper()} to confirm")
    if not check_pw(body.password):
        FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    open(os.path.join(DATA, "cmd_" + act), "w").write(str(time.time())); log("admin", action=act)
    if act == "tbstocks":
        return dict(ok=True, msg="Install requested: within about a minute the four Top Bottom stock-future bots (BEL, L&T, TMPV, TCS, buy only) "
                    "are set up in Dry run. Their cards appear in Futures; each level waits for your OK until you turn on auto-approve.")
    if act == "tbmcx":
        return dict(ok=True, msg="Install requested: within about a minute four Top Bottom MCX bots are set up in Dry run - crude mini "
                    "(both sides), silver micro and natural gas mini (buy only above the 200-day), gold petal (buy only). Their cards "
                    "appear in Futures; each level waits for your OK.")
    if act == "tbrestart":
        return dict(ok=True, msg="Top Bottom bot restart requested: within about a minute the bot restarts, re-checks your Angel positions "
                    "and carries on (or stands flat if you closed the position yourself).")
    return dict(ok=True, msg=f"{'Update' if act == 'update' else 'Restart'} requested: within about a minute the server "
                f"{'pulls the latest code and ' if act == 'update' else ''}restarts (about 10 seconds offline). Your stops stay on Angel.")


# ------------------------------------------------------------------ Connect moomoo (OpenD) from the app (24 Nov 2026)
# Amritpal sets up moomoo's API gateway from his phone. The app sends the download link, moomoo ID and LOGIN password to this server
# over HTTPS. OpenD >= 10.10 logs in interactively once and remembers the password, so the root watchdog needs the password once:
# it is written to var/cmd_opend.json (mode 600), moved by the watchdog into a 600 temp file for deploy/opend_login.py, which reads
# it and deletes it at once. It is never logged; afterwards OpenD runs with its remembered login.
OPEND_HOSTS = ("moomoo.com", "futunn.com", "futuhk.com", "futustatic.com", "moomoo.sg", "futuholdings.com", "moomooapi.com")


class OpendSetup(BaseModel):
    url: str
    account: str
    login_password: str
    password: str = ""        # the app password
    confirm: str = ""


class OpendCode(BaseModel):
    code: str


@app.post("/api/moomoo/setup")
def opend_setup(body: OpendSetup, request: Request, _=Depends(auth)):
    ip = request.client.host if request.client else "?"
    n, t0 = FAILS.get(ip, (0, 0))
    if n >= 5 and time.time() - t0 < 900:
        raise HTTPException(429, "too many attempts, wait 15 minutes")
    if body.confirm.strip().upper() != "MOOMOO":
        raise HTTPException(400, "type MOOMOO to confirm")
    if not check_pw(body.password):
        FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong app password")
    from urllib.parse import urlparse
    u = urlparse(body.url.strip()); host = (u.hostname or "").lower()
    if u.scheme != "https" or not any(host == h or host.endswith("." + h) for h in OPEND_HOSTS):
        raise HTTPException(400, "the link must be moomoo's own https download link (OpenD, Ubuntu, command line)")
    acc = body.account.strip()
    if not acc or len(acc) > 80 or any(ch in acc for ch in "<>&\"'|;$` "):
        raise HTTPException(400, "check the moomoo ID")
    if not body.login_password:
        raise HTTPException(400, "enter your moomoo login password")
    os.makedirs(DATA, exist_ok=True); path = os.path.join(DATA, "cmd_opend.json")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(dict(url=body.url.strip(), acc=acc, pw=body.login_password), f)
    log("opend_setup_requested", host=host)
    return dict(ok=True, msg="Install requested. Within about a minute your server downloads moomoo OpenD and logs in (2-3 minutes in all). "
                "Watch the log below; when it says WAITING FOR SMS CODE, enter the code moomoo texts you here.")


@app.post("/api/moomoo/code")
def opend_code(body: OpendCode, _=Depends(auth)):
    c = "".join(ch for ch in body.code if ch.isdigit())
    if not 4 <= len(c) <= 8:
        raise HTTPException(400, "enter the code from the SMS (digits only)")
    open(os.path.join(DATA, "cmd_opendcode"), "w").write(c); log("opend_code_sent")
    return dict(ok=True, msg="Code sent to OpenD (within a minute). The status below updates every minute.")


@app.get("/api/moomoo/status")
def opend_status(_=Depends(auth)):
    def rd(n):
        try:
            return open(os.path.join(DATA, n)).read()[-4000:]
        except Exception:  # noqa: BLE001
            return ""
    st = rd("opend_status.txt"); setup = (rd("opend_install.txt")[-1500:] + "\n" + rd("opend_setup.txt") + "\n" + rd("opend_unit.txt")).strip()
    low = (st + setup).lower()
    try:
        import socket
        with socket.create_connection(("127.0.0.1", int(ENV.get("MOOMOO_OPEND_PORT", "11111"))), timeout=2):
            connected = True
    except Exception:  # noqa: BLE001
        connected = False
    need_code = "waiting for sms code" in low.split("sms code passed")[-1] or ("verify" in low and "code" in low and "success" not in low.split("verify")[-1])
    need_agree = "questionnaire" in low or "disclaimer" in low or "agreement" in low
    return dict(installed=bool(st or setup), pending=os.path.exists(os.path.join(DATA, "cmd_opend.json")), port_open=connected,
                need_code=need_code, need_agreement=need_agree, status=st, setup=setup[-1500:])


# ------------------------------------------------------------------ plan + sizing
_plan = {"t": 0, "d": None}


def plan():
    if time.time() - _plan["t"] > 300 or _plan["d"] is None:
        if ENV.get("PLAN_FILE"):
            d = json.load(open(ENV["PLAN_FILE"]))
        else:
            r = requests.get(PLAN_URL, timeout=30); r.raise_for_status(); d = r.json()
        _plan.update(t=time.time(), d=d)
    return _plan["d"]


def journal():
    p = os.path.join(DATA, "journal.json")
    return json.load(open(p)) if os.path.exists(p) else {}


def save_journal(j):
    json.dump(j, open(os.path.join(DATA, "journal.json"), "w"), indent=1)


def guard(acc):
    """High-water mark of account value, drawdown vs budget, losing-streak pause."""
    p = os.path.join(DATA, "guard.json")
    g = json.load(open(p)) if os.path.exists(p) else {}
    # account value = cash + market value of holdings + today's delivery buys (buying a stock moves cash into shares; not a loss)
    # 3 Dec 2026 (Amritpal: "app should see actual money not pledged amount added"): Angel's rms "net" includes the margin from pledged
    # shares, and those shares are already counted in the holdings - the peak read ₹35.4 L on a ₹24 L account and the loss alarm fired at
    # -32%. Now: your own cash (Angel's available cash minus the pledge collateral, as the Cash figure) + holdings + today's delivery buys.
    rms = acc.get("rms") or {}; coll = float(rms.get("collateral") or 0); avail = float(rms.get("availablecash") or 0)
    cash = float(acc.get("own_cash", acc.get("cash")) or 0)   # 5 Dec 2026: ledger (pledge out) + open options at market (sold premium is owed)
    nav = cash + float(acc.get("holdings_value") or 0) + float(acc.get("positions_value") or 0)
    # 7 Dec 2026 (Auto clean-up sold PFC / SMSPHARMA / RECLTD, Rs 2.47 L, and the loss alarm read "Down 13.2% today"): shares sold today
    # leave the holdings at once but the money only reaches the ledger at settlement. Count today's sale proceeds, less whatever part
    # Angel has already credited to cash since the day's first reading (so nothing is counted twice).
    day = ist_now().date().isoformat(); co = g.get("cash_open") or {}
    if co.get("day") != day:
        co = dict(day=day, cash=cash); g["cash_open"] = co
    sold = float(acc.get("sold_today") or 0)
    if sold > 0:
        nav += max(0.0, sold - max(0.0, cash - float(co.get("cash") or cash)))
    if g.get("basis") != "own cash+holdings":                  # the measure changed: restart the peak from today's value
        g = {k: v for k, v in g.items() if k in ("streak", "pause_until")}; g["basis"] = "own cash+holdings"
        try:
            os.remove(os.path.join(DATA, "dd_alerts.json"))     # the loss alarms restart from the corrected peak too
        except OSError:
            pass
    if nav > 0:
        g["peak"] = max(float(g.get("peak") or 0), nav); g["nav"] = nav; g["t"] = ist_now().isoformat(timespec="minutes")
        json.dump(g, open(p, "w"))
    dd = (g["nav"] / g["peak"] - 1) if g.get("peak") else 0.0
    used = -dd / DD_BUDGET if DD_BUDGET else 0
    pause = g.get("pause_until")
    paused = bool(pause and ist_now().date().isoformat() < pause)
    status = "paused" if paused else "over" if used >= 1 else "warn" if used >= 0.75 else "ok"
    msg = {"ok": "On track.",
           "warn": "3/4 of your limit used. Normal in a losing stretch - keep following the rules.",
           "over": "Past your limit. Check every trade is on plan; consider a smaller budget for new trades. Never sells for you.",
           "paused": f"{STREAK} losses in a row - new buys paused until {pause}."}[status]
    return dict(peak=g.get("peak"), nav=g.get("nav"), dd_pct=round(dd * 100, 1), budget_pct=DD_BUDGET * 100, used_pct=round(used * 100),
                risk_pct=round(risk_now() * 100, 2), base_risk_pct=round(RISK * 100, 2), picks=picks(), max_pos_pct=MAX_POS_PCT * 100, streak=g.get("streak", 0), streak_max=STREAK,
                pause_until=pause, status=status, msg=msg)


# 3 Dec 2026 (Amritpal: "alert me if at any stage losses are exceeding 10 percent of total capital"): loss alarms on the Angel
# account value (cash + holdings + positions, the guard's NAV). Drawdown from the peak: 10% (his line), 15% (the drawdown budget) and
# 20% (beyond the New mix backtests' worst falls, -14% to -24%: consider the kill switch). Plus a one-day loss of 3% (leveraged bots).
# Alerts only - nothing is sold. Each level alerts once until the account recovers above it (re-armed half way back).
DD_ALERTS = [float(x) for x in ENV.get("DD_ALERT_PCTS", "10,15,20").split(",") if x.strip()]
DAY_LOSS_ALERT = float(ENV.get("DAY_LOSS_ALERT_PCT", "3"))
_DDW = {"t": 0}


def dd_watch(force=False):
    if not force and time.time() - _DDW["t"] < 600:
        return None
    _DDW["t"] = time.time()
    try:
        G = guard(account_cached(120))
    except Exception as ex:  # noqa: BLE001
        log("dd_watch", error=str(ex)[:160]); return None
    nav, peak = float(G.get("nav") or 0), float(G.get("peak") or 0)
    if nav <= 0 or peak <= 0:
        return None
    p = os.path.join(DATA, "dd_alerts.json")
    try:
        S = json.load(open(p))
    except Exception:  # noqa: BLE001
        S = {}
    day = ist_now().date().isoformat(); out = []
    if S.get("nav") and nav < 0.75 * float(S["nav"]) and not S.get("suspect"):
        S["suspect"] = True; json.dump(S, open(p, "w"))          # a 25% jump down in 10 minutes: Angel blip? wait for a 2nd reading
        return None
    S.pop("suspect", None)
    if S.get("day") != day:
        S.update(day=day, day_open=nav, day_alert=False)
    dd = (1 - nav / peak) * 100
    hit = S.setdefault("hit", [])
    for lv in DD_ALERTS:
        if dd >= lv and lv not in hit:
            hit.append(lv); out.append(lv)
            tail = (" Past the drawdown budget - check every open trade is on plan." if lv >= DD_BUDGET * 100 else "") + \
                   (" Beyond the backtests' worst falls: consider Square off bot positions or the Kill switch (Auto tab)." if lv >= 20 else "")
            alert("guard", "LOSS", f"Account down {dd:.1f}% from its peak (₹{peak:,.0f} -> ₹{nav:,.0f}), past your {lv:g}% line.{tail}",
                  key=f"dd:{lv:g}:{day}")
        elif lv in hit and dd < lv / 2:
            hit.remove(lv)                                  # recovered half way: the line is armed again
    dl = (1 - nav / float(S.get("day_open") or nav)) * 100
    if DAY_LOSS_ALERT and dl >= DAY_LOSS_ALERT and not S.get("day_alert"):
        S["day_alert"] = True
        alert("guard", "LOSS", f"Down {dl:.1f}% today (₹{float(S['day_open']):,.0f} -> ₹{nav:,.0f}). Check the bots and open positions.", key=f"dayloss:{day}")
    S.update(nav=round(nav), peak=round(peak), dd=round(dd, 2), t=ist_now().isoformat(timespec="minutes"))
    tmp = p + ".tmp"; json.dump(S, open(tmp, "w")); os.replace(tmp, p)
    return dict(S, fired=out)


def record_exit(sym, sell_px):
    """after a SELL: update the losing streak from the journal entry price; start a pause after STREAK losers."""
    J = journal(); e = J.get(sym) or {}
    p = os.path.join(DATA, "guard.json"); g = json.load(open(p)) if os.path.exists(p) else {}
    if e.get("entry"):
        g["streak"] = (g.get("streak", 0) + 1) if sell_px < e["entry"] else 0
        if g["streak"] >= STREAK:
            from datetime import timedelta
            g["pause_until"] = (ist_now().date() + timedelta(days=PAUSE_DAYS)).isoformat(); g["streak"] = 0
        json.dump(g, open(p, "w"))


# Kinds whose Angel stop sits AT the plan stop (the system sells there in its backtest). The others (Monthly ATH, Trend 9/21 buy-stops)
# exit on a closing signal, so their GTT is a safety net ATH_NET_PCT below. 13 Dec 2026 (Amritpal: "Yes"): Weekly cup (WK_STOP),
# Daily cup (DC_STOP) and 2nd landing (L2) added - they were left on the 15% net by omission when built on 5 Dec.
EXACT_STOP = ("FR", "T921", "RETEST", "PATTERN", "PAT_STOP", "VCP", "VCP_STOP", "MY_GTT", "PR", "FLAG", "BASKET", "TL", "WK_RT",
              "WK_STOP", "DC_STOP", "L2")


def protect_level(kind, stop):
    if not stop:
        return None
    if kind == "GOLD":
        return None                                      # 26 Nov 2026: the gold hedge has no stop (as tested)
    return stop if kind in EXACT_STOP else stop * (1 - ATH_NET_PCT)   # TL (6 Dec): the 4-week low is the system's own stop; WK_RT (13 Dec): Weekly cup retest, stop rim - 1 weekly ATR as tested


def _slog(e, px, why):
    """17 Nov 2026: stop history for the India journal (first protective stop, then every raise)."""
    L = e.setdefault("stop_log", []); px = round(float(px), 2)
    if not L or L[-1][1] != px:
        L.append([ist_now().date().isoformat(), px, why if L or why != "raised" else "set"]); del L[:-60]


def _protect(sym, e):
    """place the GTT stop for a filled journal entry (live only)."""
    trig = protect_level(e.get("kind"), e.get("stop"))
    if not (PROTECT and trig and e.get("qty")):
        return
    try:
        tgt = e.get("target")
        if tgt and tgt > trig:                      # 11 Nov 2026: your own picks get stop + target in one Angel GTT (OCO)
            try:
                gid, gp = broker.gtt_oco(sym, e["qty"], tgt, trig, trig * (1 - GTT_LIMIT_GAP))
                e.update(gtt_id=gid, gtt_trigger=round(trig, 2), oco=True); e.pop("gtt_error", None); e.pop("oco_error", None); _slog(e, trig, "set")
                log("gtt_oco", symbol=sym, gtt_id=gid, trigger=round(trig, 2), target=round(tgt, 2), qty=e["qty"])
                return
            except Exception as ex:  # noqa: BLE001   Angel refused the two-leg GTT: the stop goes on alone, you get told
                e["oco_error"] = str(ex)[:160]; e["oco"] = False; log("gtt_oco_error", symbol=sym, error=str(ex)[:200])
                alert("nostop", sym, f"Angel refused the stop + target GTT ({str(ex)[:60]}); the stop is placed alone. Set the target in Angel if you want it.",
                      key=f"oco:{sym}:{ist_now().date()}")
        gid, gp = broker.gtt_stop(sym, e["qty"], trig, trig * (1 - GTT_LIMIT_GAP))
        e.update(gtt_id=gid, gtt_trigger=round(trig, 2)); e.pop("gtt_error", None); _slog(e, trig, "set")
        log("gtt", symbol=sym, gtt_id=gid, trigger=round(trig, 2), qty=e["qty"])
    except Exception as ex:  # noqa: BLE001
        e["gtt_error"] = str(ex)[:200]; e["gtt_tries"] = e.get("gtt_tries", 0) + 1; e["gtt_last"] = time.time()
        log("gtt_error", symbol=sym, error=str(ex)[:200])
        if e["gtt_tries"] >= 2:
            alert("nostop", sym, f"Protective stop could NOT be placed on Angel ({str(ex)[:80]}). Place it in the Angel app.", key=f"nostop:{sym}:{ist_now().date()}")


def held_map(acc, held=None):
    """Shares held per symbol. 11 Nov 2026: Angel lists a same-day delivery buy in BOTH the holdings (T1) and the position
    book; adding the two doubled the quantity, and the protective GTT for PFC / RECLTD went on for twice the shares.
    A delivery position now adds only what the holdings don't already show; intraday positions (net qty) still add."""
    held = dict(held if held is not None else {h["symbol"]: h["qty"] for h in acc["holdings"] if h["qty"] > 0})
    base = dict(held)
    for p in acc["positions"]:
        q = p["qty"]
        if str(p.get("product")).upper() in ("DELIVERY", "CNC") and q > 0:
            extra = max(0, q - base.get(p["symbol"], 0)); base[p["symbol"]] = max(0, base.get(p["symbol"], 0) - q)
            held[p["symbol"]] = held.get(p["symbol"], 0) + extra
        else:
            held[p["symbol"]] = held.get(p["symbol"], 0) + q
    return held


TESTED_R = {"RETEST": 3.0}        # 12 Nov 2026: systems tested WITH a fixed target get it on Angel automatically (OCO)


def auto_target(e, row=None):
    """Tested target for a trade, or None. Breakout retest 3R; Bottom pattern its measured move (from the plan row);
    your own picks MY_TARGET_R. Momentum / Trend 9/21 / 9/21 any / VCP: None (their tested exit is a trailing line)."""
    if e.get("system") in TRAIL_SYS:
        return None
    entry, stop = float(e.get("entry") or 0), float(e.get("stop") or 0)
    kind, sysn = e.get("kind"), e.get("system")
    if row and row.get("target") and kind in ("RETEST", "PATTERN", "PAT_STOP"):
        return round(float(row["target"]), 2)
    if not (entry > stop > 0):
        return None
    if kind == "RETEST" or sysn == "Breakout retest":
        return round(entry + TESTED_R["RETEST"] * (entry - stop), 2)
    if kind in ("PATTERN", "PAT_STOP") or sysn == "Bottom pattern":
        return round(float(e["plan_target"]), 2) if e.get("plan_target") else None
    if kind == "MY_GTT" or sysn == "My pick":
        return round(entry + MY_TARGET_R * (entry - stop), 2)
    return None


def gtt_buy_upkeep(J, acc):
    """13 Nov 2026: system buy-stops placed as GTT buys stay valid only while the setup does. Cancel (and alert) when the month
    has changed (the trigger is that month's high), the stock left the plan, or the price is at/below the plan stop."""
    if not is_live():
        return False
    held = {h["symbol"]: h["qty"] for h in acc["holdings"] if h["qty"] > 0}
    try:
        P = plan(); plan_syms = {r["symbol"] for r in plan_rows(P) if r.get("kind") in STOP_KINDS}
    except Exception:  # noqa: BLE001
        return False
    month = ist_now().strftime("%Y-%m"); ch = False; tn = ist_now()
    mk_open = tn.weekday() < 5 and (9, 30) <= (tn.hour, tn.minute) <= (15, 25)
    for sym, e in list(J.items()):
        if sym.startswith("_") or e.get("state") != "pending" or not e.get("gtt_buy_id") or held.get(sym, 0) > 0:
            continue
        why = None
        if mk_open and e.get("entry"):
            # 19 Nov 2026: a GTT buy whose trigger sits below the market only buys on a dip - not the tested breakout entry.
            # Two checks >= 20 minutes apart with the price > CHASE above the trigger -> cancel (a real trigger fills at once).
            try:
                lt0 = broker.ltp(sym)
            except Exception:  # noqa: BLE001
                lt0 = None
            if lt0 and lt0 > float(e["entry"]) * (1 + CHASE):
                if not e.get("above_seen"):
                    e["above_seen"] = time.time(); ch = True
                elif time.time() - e["above_seen"] >= 1200:
                    why = (f"the price {lt0:.2f} is {(lt0 / float(e['entry']) - 1) * 100:.1f}% above its trigger {float(e['entry']):.2f}, "
                           f"so it would only buy on a dip, not on the breakout")
            elif e.pop("above_seen", None):
                ch = True
        if why:
            pass
        elif e.get("kind") not in STOP_KINDS:
            continue
        elif e.get("gtt_month") and e["gtt_month"] != month:
            why = "the month ended without the breakout (the trigger was last month's high)"
        elif sym not in plan_syms:
            why = "the setup is no longer in the plan"
        else:
            try:
                lt = broker.ltp(sym)
            except Exception:  # noqa: BLE001
                lt = None
            if lt and e.get("stop") and lt <= float(e["stop"]):
                why = f"the price {lt:.2f} fell to the plan stop {float(e['stop']):.2f}"
        if not why:
            continue
        try:
            broker.gtt_cancel(e["gtt_buy_id"], sym); log("gtt_buy_cancel", symbol=sym, gtt_id=e["gtt_buy_id"], why=why)
        except Exception as ex:  # noqa: BLE001
            log("gtt_buy_cancel_error", symbol=sym, error=str(ex)[:200]); continue
        J.pop(sym); J.setdefault("_done", {})[f"{sym}:{ist_now().date()}"] = dict(e, state="cancelled", text=why, ended=ist_now().date().isoformat())
        alert("exit", sym, f"GTT buy cancelled: {why}.", key=f"gttbuy:{sym}:{ist_now().date()}"); ch = True
    return ch


def backfill_targets(J, acc):
    """Open trades from a target-tested system that only have a stop GTT: cancel it and place stop + target (OCO), once.
    Skipped if the price is already at/above the target (that is a decision for you, not an automatic sell)."""
    if not (PROTECT and is_live()):
        return False
    ltp = {h["symbol"]: h.get("ltp") for h in acc["holdings"]}
    # 22 Nov 2026 (Amritpal's Angel screen: invested 19,14,187, gain +11,708 vs the app's -939): open trades use Angel's own average
    # buy price and quantity when the stock is in holdings, not the plan's order price (fills differ from the limit / trigger)
    hav = {h["symbol"]: (h.get("avg"), h.get("qty")) for h in acc["holdings"] if h.get("avg")}; today = ist_now().date().isoformat(); ch = False
    for sym, e in J.items():
        if sym.startswith("_") or e.get("state") != "open" or e.get("target") or e.get("auto_tgt") or not e.get("gtt_id") or e.get("oco"):
            continue
        t = auto_target(e)
        if not t:
            continue
        e["auto_tgt"] = today; ch = True
        if (ltp.get(sym) or 0) >= t:
            log("auto_target_skip", symbol=sym, target=t, ltp=ltp.get(sym)); continue
        e["target"] = t
        try:
            broker.gtt_cancel(e["gtt_id"], sym); log("gtt_cancel", symbol=sym, gtt_id=e["gtt_id"]); e.pop("gtt_id", None)
        except Exception as ex:  # noqa: BLE001
            log("auto_target_error", symbol=sym, error=str(ex)[:200]); continue
        e["gtt_tries"] = 0; _protect(sym, e); log("auto_target", symbol=sym, target=t, oco=bool(e.get("oco")))
    return ch


def _gone_confirmed(e):
    """19 Nov 2026: a holding counts as gone (stop filled / sold in Angel) only when it is missing in market hours
    (Mon-Fri 09:15-16:00 IST; Angel's holdings can be incomplete overnight) on two checks at least 20 minutes apart."""
    t = ist_now()
    if t.weekday() >= 5 or not ((9, 15) <= (t.hour, t.minute) <= (16, 0)):
        return False
    if not e.get("gone_seen"):
        e["gone_seen"] = time.time(); return False
    return time.time() - e["gone_seen"] >= 1200


_OB = {"d": None, "t": 0.0}


def sync(acc=None):
    """Match journal entries to Angel's order book and holdings:
    pending buy -> filled (real price/qty, then the GTT stop) / rejected / cancelled;
    exiting -> sold (record the exit, streak); open but no longer held -> the stop fired or it was sold elsewhere."""
    J = journal()
    if not J:
        return J
    try:                          # 26 Nov 2026: order book reused for 20 s (each page view used to read it again)
        if _OB["d"] is None or time.time() - _OB["t"] > 20:
            _OB.update(d=broker.orders(), t=time.time())
        book = {str(o.get("id")): o for o in _OB["d"]}
    except Exception as ex:  # noqa: BLE001
        log("sync_error", error=str(ex)[:200]); return J
    acc = acc or broker.account()
    held = {h["symbol"]: h["qty"] for h in acc["holdings"] if h["qty"] > 0}
    held = held_map(acc, held)
    today = ist_now().date().isoformat(); changed = False
    # 19 Nov 2026: undo a false "stop hit or sold outside the app" - at 02:36 IST Angel's holdings briefly left out 6 stocks
    # still held; they were dropped from tracking, written to the journal as exits and counted as losers in the streak guard.
    # If the shares are back in the holdings within 3 days, put the trade back exactly as it was.
    D = J.get("_done") or {}; restored = []
    cut = (ist_now().date() - timedelta(days=3)).isoformat()
    for k, v in list(D.items()):
        sym_ = k.split(":")[0]
        if isinstance(v, dict) and v.get("state") == "stopped or sold outside the app" and sym_ not in J and v.get("ended", "") >= cut \
                and held.get(sym_, 0) >= (v.get("qty") or 1):
            e_ = {kk: vv for kk, vv in v.items() if kk not in ("state", "exit", "ended", "gone_seen")}; e_["state"] = "open"
            J[sym_] = e_; D.pop(k); restored.append((sym_, v.get("ended"))); changed = True
    if restored:
        try:
            IJ = in_journal_load(); keep = [r for r in IJ if not any(r.get("symbol") == s_ and r.get("closed") == d_ and r.get("est")
                                                                    for s_, d_ in restored)]
            if len(keep) != len(IJ):
                in_journal_save(keep)
        except Exception as ex:  # noqa: BLE001
            log("restore_journal_error", error=str(ex)[:160])
        try:
            gp = os.path.join(DATA, "guard.json"); g = json.load(open(gp)) if os.path.exists(gp) else {}
            g["streak"] = 0; g.pop("pause_until", None); json.dump(g, open(gp, "w"))      # the streak was built from false exits
        except Exception:  # noqa: BLE001
            pass
        names = ", ".join(s_ for s_, _ in restored)
        log("restored", symbols=names)
        alert("info", names.split(",")[0], f"False alarm fixed: {names} are still in your Angel holdings. Tracking and stops restored.",
              key=f"restored:{today}:{names}")
    for sym, e in list(J.items()):
        st = e.get("state", "open")
        tu = e.get("topup") if isinstance(e, dict) else None
        if tu and book.get(str(tu.get("order_id"))):     # 26 Nov 2026: a Gold top-up order -> add the filled units to the trade
            o_ = book[str(tu["order_id"])]; s_ = str(o_.get("status", "")).lower(); f_ = int(o_.get("filled") or 0)
            if s_ in ("complete", "cancelled", "rejected"):
                if f_ > 0:
                    q0 = int(e.get("qty") or 0); a_ = float(o_.get("avg") or tu.get("price") or 0)
                    e["entry"] = round((q0 * float(e.get("entry") or a_) + f_ * a_) / (q0 + f_), 2) if q0 + f_ else a_
                    e["qty"] = q0 + f_; log("topup_filled", symbol=sym, qty=f_, total=e["qty"])
                e.pop("topup", None); changed = True
        ad = e.get("add") if isinstance(e, dict) and st == "open" else None
        if ad:                                           # 2 Dec 2026: a swing-high add -> more shares in the same trade, stop resized
            f_ = 0; a_ = float(ad.get("trigger") or ad.get("price") or 0); fin = False
            if ad.get("order_id"):
                o_ = book.get(str(ad["order_id"]))
                s_ = str((o_ or {}).get("status", "")).lower()
                if o_ and s_ in ("complete", "cancelled", "rejected"):
                    f_ = int(o_.get("filled") or 0); a_ = float(o_.get("avg") or a_); fin = True
                elif not o_ and ad.get("day", today) < today:
                    fin = True                                                          # the day order lapsed unseen
            elif ad.get("gtt_buy_id") and held.get(sym, 0) > int(e.get("qty") or 0):
                f_ = int(held[sym]) - int(e.get("qty") or 0); fin = True
            if fin:
                e.pop("add", None); changed = True
                if f_ > 0:
                    q0 = int(e.get("qty") or 0)
                    e["entry"] = round((q0 * float(e.get("entry") or a_) + f_ * a_) / (q0 + f_), 2) if q0 + f_ else a_
                    e.update(qty=q0 + f_, add_done=today, add_qty=f_, add_px=round(a_, 2)); log("add_filled", symbol=sym, qty=f_, total=e["qty"])
                    ok_ = True
                    if e.get("gtt_id") and e.get("oco"):
                        try:
                            broker.gtt_cancel(e["gtt_id"], sym); e.pop("gtt_id", None); _protect(sym, e); ok_ = bool(e.get("gtt_id"))
                        except Exception as ex:  # noqa: BLE001
                            ok_ = False; log("gtt_error", symbol=sym, error=str(ex)[:200])
                    elif e.get("gtt_id") and e.get("gtt_trigger"):
                        try:
                            gid, _p = broker.gtt_modify(e["gtt_id"], sym, e["qty"], e["gtt_trigger"], e["gtt_trigger"] * (1 - GTT_LIMIT_GAP)); e["gtt_id"] = gid
                        except Exception as ex:  # noqa: BLE001
                            ok_ = False; log("gtt_error", symbol=sym, error=str(ex)[:200])
                    alert("filled", sym, f"Added {f_} shares to {sym} at about ₹{a_:,.2f} (swing-high add); now {e['qty']} shares. "
                          + ("The stop on Angel now covers all of them." if ok_ else "Resizing the stop on Angel FAILED - set it for all shares in Angel."),
                          key=f"addfill:{sym}:{today}")
                else:
                    e["add_done"] = "not filled " + today; log("add_not_filled", symbol=sym)
        o = book.get(str(e.get("order_id"))) if st in ("pending", "exiting") else None
        stat = str((o or {}).get("status", "")).lower()
        if st == "open" and e.get("qty") and 0 < held.get(sym, 0) < e["qty"]:
            # 11 Nov 2026: a stop sized for more shares than you hold (same-day buys were counted twice) -> resize it
            old = e["qty"]; e["qty"] = int(held[sym]); changed = True; log("qty_fix", symbol=sym, old=old, new=e["qty"])
            if e.get("gtt_id") and e.get("oco"):
                try:
                    broker.gtt_cancel(e["gtt_id"], sym); e.pop("gtt_id", None); _protect(sym, e); log("gtt_resized", symbol=sym, qty=e["qty"], oco=True)
                except Exception as ex:  # noqa: BLE001
                    log("gtt_error", symbol=sym, error=str(ex)[:200])
            elif e.get("gtt_id") and e.get("gtt_trigger"):
                try:
                    gid, _p = broker.gtt_modify(e["gtt_id"], sym, e["qty"], e["gtt_trigger"], e["gtt_trigger"] * (1 - GTT_LIMIT_GAP))
                    e["gtt_id"] = gid; log("gtt_resized", symbol=sym, qty=e["qty"])
                except Exception as ex:  # noqa: BLE001
                    log("gtt_error", symbol=sym, error=str(ex)[:200])
                    alert("nostop", sym, f"Stop GTT is for {old} shares but you hold {e['qty']}; resize failed ({str(ex)[:60]}). Edit it in Angel.",
                          key=f"qtyfix:{sym}:{today}")
        if st == "pending" and o:
            if stat == "complete" or (stat in ("cancelled", "rejected") and (o.get("filled") or 0) > 0):
                e.update(state="open", entry=float(o.get("avg") or e["entry"]), qty=int(o.get("filled") or e["qty"]), filled=today)
                log("filled", symbol=sym, price=e["entry"], qty=e["qty"]); _protect(sym, e); changed = True
            elif stat in ("rejected", "cancelled"):
                log("not_filled", symbol=sym, status=stat, text=o.get("text")); J.pop(sym); changed = True
                e2 = dict(e, state=stat, text=o.get("text"), ended=today); J.setdefault("_done", {})[f"{sym}:{today}"] = e2
            else:
                e["order_status"] = o.get("status")
        elif st == "pending" and e.get("gtt_buy_id") and held.get(sym, 0) > 0:
            e.update(state="open", qty=int(held[sym]), filled=today); log("filled", symbol=sym, gtt=True, qty=e["qty"])
            alert("filled", sym, f"Your GTT buy filled: {e['qty']} shares. Protective stop going on Angel now.", key=f"filled:{sym}:{today}")
            _protect(sym, e); changed = True
            if e.get("kind") == "MY_GTT":
                mp = mypicks(); mp.pop(sym, None); _save_mypicks(mp)                      # done: the pick becomes an open trade
        elif st == "pending" and not o and e.get("since", today) < today and held.get(sym, 0) > 0:
            e.update(state="open", filled=today); _protect(sym, e); changed = True      # filled yesterday; book rolled over
        elif st == "open" and held.get(sym, 0) > 0 and not e.get("gtt_id") and e.get("gtt_tries", 0) < 4 \
                and time.time() - e.get("gtt_last", 0) > 600:
            _protect(sym, e); changed = True                                          # retry a failed protective stop
        elif st == "exiting" and o and stat in ("cancelled", "rejected") and held.get(sym, 0) > 0:
            # 19 Dec 2026 (audit): the sell did not go through but the stop GTT was already cancelled - back to open, stop re-placed now
            e.update(state="open", qty=int(held[sym]), gtt_tries=0, gtt_last=0); e.pop("order_id", None); e.pop("gtt_id", None)
            _protect(sym, e); changed = True; log("sell_not_filled", symbol=sym, status=stat, text=o.get("text"))
            alert("nostop", sym, f"The sell of {sym} was {stat} ({str(o.get('text') or '')[:60]}) - still held; the protective stop is "
                  + ("back on Angel." if e.get("gtt_id") else "NOT back on Angel - place it in the Angel app."), key=f"sellfail:{sym}:{today}")
        elif st == "exiting" and o and stat == "complete":
            px = float(o.get("avg") or e.get("exit_px") or 0); record_exit(sym, px); log("sold", symbol=sym, price=px); _cancel_add(sym, e, "trade sold")
            alert("sold", sym, f"Sold {e.get('qty')} at ₹{px:,.2f}.", key=f"sold:{sym}:{today}")
            J.pop(sym); J.setdefault("_done", {})[f"{sym}:{today}"] = dict(e, state="sold", exit=px, ended=today); changed = True
            in_journal_from_app(sym, e, px, today, "sold (app)", est=False)
        elif st == "open" and held.get(sym, 0) > 0 and e.get("gone_seen"):
            e.pop("gone_seen", None); changed = True                                  # it was a blip: still held
        elif st == "open" and held.get(sym, 0) <= 0 and (e.get("gtt_id") or e.get("filled", today) < today) and not _gone_confirmed(e):
            changed = True                                                            # first sighting: wait for a second check
        elif st == "open" and held.get(sym, 0) <= 0 and (e.get("gtt_id") or e.get("filled", today) < today):
            px = float(e.get("gtt_trigger") or 0) * (1 - GTT_LIMIT_GAP / 2) or e["entry"]
            hit_tgt = False
            # 22 Nov 2026: an intraday square-off was booked at the crash-guard GTT price (ANGELONE 352 -> 259, -21,367) - use Angel's
            # real SELL fills from today's trade book when there are any; the GTT price stays only as the fallback estimate
            real_px = None
            try:
                fills = [t for t in broker.trades() if t.get("symbol") == sym and str(t.get("side")).upper() == "SELL" and t.get("exchange") in (None, "NSE")]
                q_ = sum(t["qty"] for t in fills)
                if q_ > 0:
                    real_px = sum(t["qty"] * t["price"] for t in fills) / q_
            except Exception:  # noqa: BLE001
                real_px = None
            if e.get("oco") and e.get("target") and e.get("gtt_trigger"):      # which leg of the stop + target GTT filled?
                try:
                    lt = broker.ltp(sym); hit_tgt = bool(lt) and lt >= (e["target"] + e["gtt_trigger"]) / 2
                except Exception:  # noqa: BLE001
                    pass
                if hit_tgt:
                    px = e["target"] * 0.9975
            if real_px:
                px = round(real_px, 2)
            record_exit(sym, px); log("gone", symbol=sym, assumed_px=px, target=hit_tgt); _cancel_add(sym, e, "trade ended on Angel")
            # 25 Nov 2026 (Amritpal: "when I sell in Angel will the GTT be cancelled automatically?"): sold by hand -> the app's stop
            # GTT is still waiting on Angel; cancel it (a GTT that already fired is simply gone - the cancel error is ignored)
            if e.get("gtt_id") and real_px:
                try:
                    broker.gtt_cancel(e["gtt_id"], sym); log("gtt_cancel", symbol=sym, gtt_id=e["gtt_id"], why="sold in Angel")
                except Exception as ex:  # noqa: BLE001
                    log("gtt_cancel_error", symbol=sym, error=str(ex)[:160])
            if hit_tgt:
                alert("sold", sym, f"Target hit: {e.get('qty')} shares sold near ₹{e['target']:,.2f} (your stop + target GTT).", key=f"stop:{sym}:{today}")
            else:
                alert("stop", sym, f"Stop hit or sold outside the app: {e.get('qty')} shares gone from Angel"
                      + (f" (stop ₹{e['gtt_trigger']:,.2f})" if e.get("gtt_trigger") else "") + ".", key=f"stop:{sym}:{today}")
            J.pop(sym); J.setdefault("_done", {})[f"{sym}:{today}"] = dict(e, state="sold (Angel fill)" if real_px else "stopped or sold outside the app", exit=px, ended=today, est=not real_px); changed = True
            in_journal_from_app(sym, e, px, today, "sold in Angel" if real_px else "target (GTT)" if hit_tgt else "stop (GTT) or sold in Angel", est=not real_px)
    changed = backfill_targets(J, acc) or changed
    changed = gtt_buy_upkeep(J, acc) or changed
    if changed:
        d = J.get("_done") or {}
        if len(d) > 200:
            J["_done"] = dict(list(d.items())[-200:])
        save_journal(J)
    return J


def retry_protect():
    """place any missing protective stop now (open trades still held, no GTT yet)."""
    J = journal(); acc = broker.account(); held = {h["symbol"]: h["qty"] for h in acc["holdings"] if h["qty"] > 0}
    held = held_map(acc, held)
    done = []
    for sym, e in J.items():
        if not sym.startswith("_") and e.get("state") == "open" and not e.get("gtt_id") and held.get(sym, 0) > 0:
            e["gtt_tries"] = 0; _protect(sym, e); done.append(dict(symbol=sym, gtt_id=e.get("gtt_id"), trigger=e.get("gtt_trigger"), error=e.get("gtt_error")))
    save_journal(J)
    return done


# Daily trail (9 Nov 2026): the protective GTT follows the system's own level, only ever up.
# Momentum (Monthly ATH): TRAIL_GAP below the 30-week SMA of completed weekly closes; Trend 9/21: TRAIL_GAP below the daily EMA 21.
# The systems still EXIT on closes (weekly close < SMA30, daily EMA9 < EMA21: "Sell next open" in Live); the GTT is the crash guard.
# Other systems keep their tested static stop (9/21 any stock: 5-day low; retests: 1 ATR). Runs 08:40-09:10 IST on weekdays,
# or from the app (/api/trail). Dry run: computes and shows the new level, changes nothing on Angel.
TRAIL_GAP = float(ENV.get("TRAIL_GAP_PCT", str(ATH_NET_PCT * 100))) / 100
TRAIL_SYS = ("Monthly ATH", "Trend 9/21")


def _weekly_sma30(c, last=False):
    """c: [(date, o, h, l, close)] completed daily candles -> 30-week SMA of completed weekly (Friday) closes, or None.
    last=True: (sma, last completed weekly close)."""
    from datetime import date as _d, timedelta as _td
    wk = {}
    for d, *_x, cl in c:
        dd = _d.fromisoformat(d); end = dd + _td(days=(4 - dd.weekday()) % 7)
        wk[end] = cl                                     # last close of that week
    today = ist_now().date()
    ends = sorted(k for k in wk if k < today or (k == today and ist_now().hour >= 16))
    if len(ends) < 30:
        return (None, None) if last else None
    sma = sum(wk[k] for k in ends[-30:]) / 30
    return (sma, wk[ends[-1]]) if last else sma


def _ema21(c):
    if len(c) < 60:
        return None
    a = 2 / 22; e = c[0][4]
    for x in c[1:]:
        e = a * x[4] + (1 - a) * e
    return e


def trail(force=False):
    today = ist_now().date().isoformat(); path = os.path.join(DATA, "trail.json")
    J = journal(); acc = account_cached(0)
    held = {h["symbol"]: h["qty"] for h in acc["holdings"] if h["qty"] > 0}
    live = is_live(); out = []
    for sym, e in J.items():
        if sym.startswith("_") or e.get("state") != "open" or held.get(sym, 0) <= 0 or e.get("system") not in TRAIL_SYS:
            continue
        cur = float(e.get("gtt_trigger") or 0)
        try:
            c = broker.daily_candles(sym)
            lvl = _weekly_sma30(c) if e["system"] == "Monthly ATH" else _ema21(c)
            if not lvl:
                out.append(dict(symbol=sym, result="not enough history")); continue
            guard = round(lvl * (1 - TRAIL_GAP), 2); last = c[-1][4]
            r = dict(symbol=sym, system=e["system"], level=round(lvl, 2), level_name="30-wk SMA" if e["system"] == "Monthly ATH" else "EMA 21",
                     close=round(last, 2), old=cur or None, new=guard)
            if not e.get("gtt_id"):
                r["result"] = "no stop on Angel yet (Retry stop first)"
            elif guard <= cur * 1.002:
                r["result"] = "unchanged (the stop only moves up)"; r["new"] = cur
            elif guard >= last * 0.97:
                r["result"] = "skipped: too close to the price"
            elif not live:
                r["result"] = "dry run: would raise"
            else:
                broker.gtt_modify(e["gtt_id"], sym, e.get("qty") or held[sym], guard, guard * (1 - GTT_LIMIT_GAP))
                e.update(gtt_trigger=guard, trail_prev=cur or None, trail_level=round(lvl, 2), trail_at=today); _slog(e, guard, "raised")
                log("gtt_trail", symbol=sym, old=cur, new=guard, level=round(lvl, 2)); r["result"] = "raised"
                alert("raised", sym, f"Stop raised to ₹{guard:,.2f}" + (f" from ₹{cur:,.2f}" if cur else "") + ".", key=f"raised:{sym}:{today}")
            out.append(r)
        except Exception as ex:  # noqa: BLE001
            out.append(dict(symbol=sym, result=f"error, stop left where it was: {str(ex)[:120]}"))
            log("gtt_trail_error", symbol=sym, error=str(ex)[:200])
    save_journal(J)
    json.dump(dict(day=today, at=ist_now().strftime("%H:%M"), live=live, results=out), open(path, "w"))
    return out


# ------------------------------------------------------------------ swing-high add (2 Dec 2026)
# Amritpal: "I want to add on second attempt to cross swing high" -> "Yes build with auto add too". Tested in
# tools/research/swing_add_test.py / swing_add_alloc.py (claude/swing-high-second-attempt-add-test.md): NSE 2007-26 with live sizing
# 15.3% -> 19.0%/yr (2017+ 20.9% -> 25.1%, last 2y 14.5% -> 20.2%), worst fall 2-5 points deeper.
# Inside an open Momentum / Trend 9/21 trade (daily candles from the fill date):
#   swing high  = a daily high above the 5 highs before and the 5 after (known 5 days later)
#   first try   = a later swing high within 0.97-1.02x of an earlier one, with no daily close above the earlier one in between
#   add         = buy above the higher of the two + 0.15% (GTT buy waiting on Angel), ONCE per trade; 1% risk to the system's
#                 line (Momentum 30-week SMA, Trend 9/21 EMA 21; at least 4% under the trigger), the stock topped at MAX_POS_PCT,
#                 sold with the trade. A level already crossed before the app saw it is left (the add is missed, not chased).
ADD_K = 5
ADD_BUF = 0.0015


def swing_add_level(c, since):
    """c: completed daily candles [(date, o, h, l, close)], since: the trade's fill date -> dict(state=armed|crossed|none, ...)."""
    D = [x[0] for x in c]; h = [x[2] for x in c]; cl = [x[4] for x in c]; n = len(c)
    i0 = next((i for i, d in enumerate(D) if d >= since), None)
    if i0 is None:
        return dict(state="none", why="no candles since the entry")
    sh = []; lvl = None; first = second = None
    for j in range(i0 + 1, n):
        if lvl is not None and h[j] > lvl * (1 + ADD_BUF):
            return dict(state="crossed", level=round(lvl, 2), first=first, second=second, crossed=D[j])
        s_ = j - ADD_K
        if s_ > i0 and s_ - ADD_K >= 0 and h[s_] >= max(h[s_ - ADD_K:j + 1]):
            new = h[s_]; since_hi = max(h[s_ + 1:j + 1])
            if lvl is None:
                for pi, pv in reversed(sh):
                    if 0.97 * pv <= new <= 1.02 * pv and max(cl[pi + 1:s_ + 1]) <= pv:
                        L = max(pv, new)
                        if since_hi <= L * (1 + ADD_BUF):
                            lvl = L; first = [D[pi], round(pv, 2)]; second = [D[s_], round(new, 2)]
                        break
            sh.append((s_, new))
    if lvl is None:
        return dict(state="none", swing_highs=[[D[i], round(v, 2)] for i, v in sh[-3:]])
    return dict(state="armed", level=round(lvl, 2), first=first, second=second)


def _addp():
    return os.path.join(DATA, "add_levels.json")


def add_levels_load():
    try:
        return json.load(open(_addp()))
    except Exception:  # noqa: BLE001
        return {}


def add_levels(force=False):
    """once a morning (with the stop raise) or from the app: the add level of every open Momentum / Trend 9/21 trade."""
    today = ist_now().date().isoformat(); old = add_levels_load()
    if not force and old.get("day") == today:
        return old
    J = journal(); rows = {}
    for sym, e in J.items():
        if sym.startswith("_") or not isinstance(e, dict) or e.get("state") != "open" or e.get("system") not in TRAIL_SYS:
            continue
        if e.get("add_done"):
            rows[sym] = dict(state="done", on=e["add_done"]); continue
        try:
            c = broker.daily_candles(sym)
            a = swing_add_level(c, e.get("filled") or e.get("since") or today)
            if a["state"] == "armed":
                ref = _weekly_sma30(c) if e["system"] == "Monthly ATH" else _ema21(c)
                trig = round(a["level"] * (1 + ADD_BUF), 2)
                a.update(trigger=trig, stop=round(min(ref or trig * 0.96, trig * 0.96), 2), ref=round(ref, 2) if ref else None,
                         ref_name="30-wk SMA" if e["system"] == "Monthly ATH" else "EMA 21", close=round(c[-1][4], 2))
            rows[sym] = a
        except Exception as ex:  # noqa: BLE001
            rows[sym] = dict(state="error", why=str(ex)[:120])
    d = dict(day=today, at=ist_now().strftime("%H:%M"), rows=rows)
    try:
        tmp = _addp() + ".tmp"; json.dump(d, open(tmp, "w")); os.replace(tmp, _addp())
    except Exception:  # noqa: BLE001
        pass
    log("add_levels", armed=[k for k, v in rows.items() if v.get("state") == "armed"])
    return d


def _cancel_add(sym, e, why):
    """a pending add GTT goes when its trade ends (sold / stopped) - never leave a buy behind for a closed trade."""
    a = e.get("add") if isinstance(e, dict) else None
    if not a or not a.get("gtt_buy_id"):
        return
    try:
        broker.gtt_cancel(a["gtt_buy_id"], sym); log("add_gtt_cancel", symbol=sym, gtt_id=a["gtt_buy_id"], why=why)
    except Exception as ex:  # noqa: BLE001
        log("add_gtt_cancel_error", symbol=sym, error=str(ex)[:160])
        alert("nostop", sym, f"The add GTT buy for {sym} ({a.get('trigger')}) could not be cancelled after the trade ended - cancel it in Angel.",
              key=f"addcancel:{sym}:{ist_now().date()}")
    e.pop("add", None)


def add_rows(J, held, ltp, cap, RK, left, sw_left):
    """plan rows for the armed adds (after the new entries have taken their cash)."""
    out = []; AD = (add_levels_load().get("rows") or {})
    for sym, a in AD.items():
        e = J.get(sym)
        if a.get("state") != "armed" or not e or e.get("state") != "open" or held.get(sym, 0) <= 0 or e.get("system") not in TRAIL_SYS:
            continue
        bk = SYS_BUCKET.get(e["system"], "mom"); E = float(a["trigger"]); stop = float(a["stop"])
        cur = held.get(sym, 0) * float(ltp.get(sym) or e.get("entry") or 0)
        why = ""; q = 0
        if e.get("add"):
            why = "add order sent - waiting for the fill"
        elif e.get("add_done"):
            why = "already added once to this trade"
        elif cur >= MAX_POS_PCT * cap * 0.98:
            why = f"already {cur / cap * 100:.0f}% of capital in {sym} (max {MAX_POS_PCT * 100:.0f}%)"
        elif E > stop > 0:
            avail = left if bk == "mom" else sw_left
            q = math.floor(min(RK * cap / (E - stop), (MAX_POS_PCT * cap - cur) / E, MAX_ORDER_VALUE / E, max(0.0, avail) / E))
            if q <= 0:
                why = "not enough cash for the add" + ("" if bk == "mom" else f" ({SWING_RESERVE * 100:.0f}% kept for Momentum)")
        f_, s_ = a.get("first") or ["", 0], a.get("second") or ["", 0]
        out.append(dict(id=f"ADD-{sym}-{a['level']}", symbol=sym, name="", system=e["system"], bucket=bk, tier="swing" if bk == "tf" else "top",
                        kind="ADD_STOP", order="STOPLOSS_LIMIT", side="BUY", when="GTT buy at the trigger (waits on Angel until it trades there)",
                        trigger=E, price=round(E * 1.01, 2), ref=a.get("close"), stop=stop, exit_rule="sold with the trade (the system's exit)",
                        note=(f"Add to your {sym} ({e['system']}): swing high {f_[1]} on {f_[0]}, second try {s_[1]} on {s_[0]} failed; "
                              f"buy above {a['level']} + 0.15% = {E}; 1% risk to the {a.get('ref_name')} ({stop}); once per trade"),
                        risk_pct=round((1 - stop / E) * 100, 1), add=True, qty=max(0, q), value=round(max(0, q) * E, 0),
                        risk_amt=round(max(0, q) * (E - stop), 0), pct_cap=round(max(0, q) * E / cap * 100, 1) if cap else None, skip=why, surv=False))
        if q > 0:
            if bk == "mom":
                left -= q * E
            else:
                sw_left -= q * E
    return out


def last_trail():
    try:
        return json.load(open(os.path.join(DATA, "trail.json")))
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ adopt holdings (9 Nov 2026)
# Holdings bought outside the app can be handed to Momentum or Trend 9/21 - ONLY when you confirm each one ("ADOPT <SYM>").
# The app suggests a system from the stock's own chart; you decide. Adopted = journal entry (system, your avg price, qty)
# -> protective GTT (live), the daily stop raise, and the system's sell signal (weekly close < 30-wk SMA, or EMA 9 < EMA 21).
# "RELEASE <SYM>" hands it back: GTT cancelled, the shares stay in your account untouched.
PIE_ETFS = ("NIFTYBEES", "MID150BEES", "GOLDBEES", "MON100", "LIQUIDBEES", "LIQUIDCASE", "JUNIORBEES", "BANKBEES", "MAFANG")
_ADC = {}


def bot_held():
    """16 Dec 2026: NSE shares a live bot holds now (the Top Bottom cash bots record BEL / LT / BANKBEES as "BEL-EQ") - never adopted,
    never offered to Manage: a second system's stop on them would fight the bot."""
    try:
        T = auto_trades(days=120).get("trades") or []
    except Exception:  # noqa: BLE001
        return set()
    out = set()
    for t in T:
        if t.get("live") and t.get("state") == "open":
            n = str(t.get("name") or "")
            out.add(n[:-3] if n.endswith("-EQ") else n)
    return out


def is_etf(sym):
    """ETFs (NIFTYBEES, ITBEES, MON100, ...ETF, ...IETF) are left out of the stock systems."""
    return sym in PIE_ETFS or sym.endswith("BEES") or sym.endswith("ETF") or sym in ("MON100", "MAFANG", "MAHKTECH", "HNGSNGBEES")


def _ema(c, n):
    if len(c) < n * 3:
        return None
    a = 2 / (n + 1); e = c[0][4]
    for x in c[1:]:
        e = a * x[4] + (1 - a) * e
    return e


def chart_read(sym):
    """30-week SMA, EMA 9/21 and the last completed close, from Angel daily candles (cached for the IST day)."""
    k = (sym, ist_now().date().isoformat())
    if k not in _ADC:
        c = broker.daily_candles(sym); sma, wkc = _weekly_sma30(c, last=True)
        _ADC[k] = dict(close=round(c[-1][4], 2) if c else None, sma30=sma, week_close=wkc, ema9=_ema(c, 9), ema21=_ema(c, 21), n=len(c))
    return _ADC[k]


_ATHS = {}


def ath_scan_row(sym):
    """The evening ATH scan's latest row for this stock (base length decides the system), cached for the IST day."""
    k = ist_now().date().isoformat()
    if _ATHS.get("day") != k:
        try:
            d = requests.get(PLAN_URL.rsplit("/", 1)[0] + "/ath.json", timeout=30).json(); rows = {}
            for x in d.get("tracked") or []:
                if x["symbol"] not in rows or str(x.get("date")) > str(rows[x["symbol"]].get("date")):
                    rows[x["symbol"]] = x
            _ATHS.update(day=k, rows=rows)
        except Exception as ex:  # noqa: BLE001
            log("ath_scan_error", error=str(ex)[:160]); return None
    return _ATHS.get("rows", {}).get(sym)


def adopt_suggest(sym):
    r = chart_read(sym); cl, sma, e9, e21 = r["close"], r["sma30"], r["ema9"], r["ema21"]
    if not cl or not sma:
        return dict(suggest=None, why="not enough price history", **r)
    a = ath_scan_row(sym)           # 11 Nov 2026: a scanned breakout's base length picks the system, as the backtests did
    if a and a.get("status") == "open" and (a.get("base_months") or 0) >= 24 and cl > sma:
        return dict(suggest="Monthly ATH", stop=round(sma, 2), protect=round(sma * (1 - ATH_NET_PCT), 2),
                    why=f"Momentum breakout ({a.get('base_months')}-month base): held until a weekly close below the 30-week SMA {sma:,.2f}", **r)
    if a and 12 <= (a.get("base_months") or 0) < 24 and a.get("tf_status") == "open" and e9 and e21 and e9 > e21:
        return dict(suggest="Trend 9/21", stop=round(e21, 2), protect=round(e21 * (1 - ATH_NET_PCT), 2),
                    why=f"Trend 9/21 breakout ({a.get('base_months')}-month base): held until EMA 9 closes below EMA 21 ({e21:,.2f})", **r)
    if cl > sma:
        return dict(suggest="Monthly ATH", stop=round(sma, 2), protect=round(sma * (1 - ATH_NET_PCT), 2),
                    why=f"above its 30-week SMA {sma:,.2f}: Momentum holds it until a weekly close below", **r)
    if e9 and e21 and e9 > e21:
        return dict(suggest="Trend 9/21", stop=round(e21, 2), protect=round(e21 * (1 - ATH_NET_PCT), 2),
                    why=f"below its 30-week SMA but EMA 9 is above EMA 21 ({e21:,.2f}): Trend 9/21 holds it until EMA 9 drops under",
                    **r)
    return dict(suggest=None, why="below its 30-week SMA and EMA 9 is under EMA 21: neither system would hold it now", **r)


@app.get("/api/adopt")
def adopt_list(_=Depends(auth)):
    J = journal(); acc = account_cached(0); out = []; held = bot_held()
    for h in acc["holdings"]:
        sym = h["symbol"]
        if h["qty"] <= 0 or is_etf(sym) or sym in held or (sym in J and J[sym].get("state") in ("open", "pending", "exiting")):
            continue
        row = dict(symbol=sym, qty=h["qty"], avg=h.get("avg"), ltp=h.get("ltp"))
        try:
            row.update(adopt_suggest(sym))
        except Exception as ex:  # noqa: BLE001
            row.update(suggest=None, why=f"couldn't read the chart: {angel_msg(ex)}")
        out.append(row)
    adopted = [dict(symbol=k, system=e.get("system"), qty=e.get("qty"), since=e.get("since")) for k, e in J.items()
               if not k.startswith("_") and e.get("adopted") and e.get("state") == "open"]
    return dict(mode="LIVE" if is_live() else "DRY RUN", holdings=out, adopted=adopted, net_pct=ATH_NET_PCT * 100)


class Adopt(BaseModel):
    symbol: str
    system: str
    confirm: str


@app.post("/api/adopt")
def adopt(body: Adopt, _=Depends(auth)):
    sym = body.symbol.upper().strip()
    if body.system not in ("Monthly ATH", "Trend 9/21"):
        raise HTTPException(400, "system must be Momentum (Monthly ATH) or Trend 9/21")
    if body.confirm.strip().upper() != f"ADOPT {sym}":
        raise HTTPException(400, f'confirm must be "ADOPT {sym}"')
    if is_etf(sym):
        raise HTTPException(400, "ETFs are not managed by the stock systems")
    J = journal()
    if sym in J and J[sym].get("state") in ("open", "pending", "exiting"):
        raise HTTPException(409, "already managed by the app")
    acc = account_cached(0); h = next((x for x in acc["holdings"] if x["symbol"] == sym and x["qty"] > 0), None)
    if not h:
        raise HTTPException(404, "not in your Angel holdings")
    r = chart_read(sym)
    lvl = r["sma30"] if body.system == "Monthly ATH" else r["ema21"]
    if not lvl:
        raise HTTPException(400, "not enough price history to set the system level")
    e = dict(since=ist_now().date().isoformat(), system=body.system, kind="ADOPT", stop=round(lvl, 2), entry=float(h.get("avg") or h.get("ltp") or 0),
             qty=int(h["qty"]), state="open", adopted=True, adopt_px=float(h.get("ltp") or 0) or None)
    prot = round(protect_level("ADOPT", lvl), 2)
    if not is_live():
        log("adopt_dry", symbol=sym, system=body.system, stop=e["stop"], protect=prot)
        return dict(ok=True, mode="DRY RUN", adopted=False, entry=e, protect=prot,
                    msg="Dry run: nothing changed. In Live mode this hands it to the system and places the protective stop on Angel.")
    J[sym] = e; _protect(sym, e); save_journal(J); log("adopt", symbol=sym, system=body.system, stop=e["stop"], gtt=e.get("gtt_id"))
    return dict(ok=True, mode="LIVE", adopted=True, entry=e, protect=e.get("gtt_trigger"), gtt_error=e.get("gtt_error"))

# 3 Dec 2026 (Amritpal: "if exit has fired, app should auto sell it or gtt should have triggered" -> chose "Auto-adopt eligible ones"
# and "Offer a Sell row" for holdings whose system exit already fired). The same test as the Portfolio line: the evening ATH scan's
# latest breakout for the stock - base >= 24 months and still open = Momentum; base 12-24 months with the 9/21 trade open = Trend 9/21.
AUTO_ADOPT = ENV.get("AUTO_ADOPT", "1") == "1"


def system_state(sym):
    """-> dict(system=Monthly ATH | Trend 9/21 | None, exited=bool, date=exit date) from the latest ATH-scan breakout."""
    a = ath_scan_row(sym)
    if not a:
        return dict(system=None, exited=False, date=None)
    bm = a.get("base_months") or 0
    if bm >= 24:
        return dict(system="Monthly ATH", exited=a.get("status") != "open", date=a.get("exit_date") if a.get("status") != "open" else None, base=bm)
    if bm >= 12:
        st_ = a.get("tf_status")
        if st_ == "open":
            return dict(system="Trend 9/21", exited=False, date=None, base=bm)
        if st_:
            return dict(system="Trend 9/21", exited=True, date=a.get("tf_exit_date"), base=bm)
    return dict(system=None, exited=False, date=None)


def auto_adopt(force=False):
    """each evening (20:30-23:00 IST, after the scans): every Angel holding the app doesn't manage yet that sits in an OPEN Momentum /
    Trend 9/21 breakout is adopted into that system (protective GTT + the system's exit, sold by Auto sell). Live only."""
    t = ist_now(); day = t.date().isoformat()
    if not AUTO_ADOPT or (not force and not (t.weekday() < 5 and (20, 30) <= (t.hour, t.minute) <= (23, 0))):
        return None
    c = auto_cfg()
    if not force and c.get("done", {}).get("adopt") == day:
        return None
    c.setdefault("done", {})["adopt"] = day; _auto_save(c)
    J = journal(); acc = account_cached(0); done = []; held = bot_held()
    for h in acc["holdings"]:
        sym = h["symbol"]
        if h["qty"] <= 0 or is_etf(sym) or sym in held or (sym in J and J[sym].get("state") in ("open", "pending", "exiting")):
            continue
        try:
            ss = system_state(sym)
            if not ss["system"] or ss["exited"]:
                continue
            r = chart_read(sym); lvl = r["sma30"] if ss["system"] == "Monthly ATH" else r["ema21"]
            if not lvl or not r.get("close"):
                continue
            if ss["system"] == "Trend 9/21" and not (r["ema9"] and r["ema21"] and r["ema9"] > r["ema21"]):
                continue                                    # the 9/21 is already crossed down on Angel's own candles: not adopted
            e = dict(since=day, system=ss["system"], kind="ADOPT", stop=round(lvl, 2), entry=float(h.get("avg") or h.get("ltp") or 0),
                     qty=int(h["qty"]), state="open", adopted=True, auto_adopted=True, adopt_px=float(h.get("ltp") or 0) or None)
            if not is_live():
                done.append(f"{sym} -> {ss['system']} (dry run: not adopted)"); continue
            J[sym] = e; _protect(sym, e); save_journal(J)
            log("auto_adopt", symbol=sym, system=ss["system"], stop=e["stop"], gtt=e.get("gtt_id"))
            done.append(f"{sym} -> {'Momentum' if ss['system'] == 'Monthly ATH' else 'Trend 9/21'} (stop {e['stop']:,.2f}"
                        + (", GTT on Angel)" if e.get("gtt_id") else ", GTT NOT placed - check Live)"))
        except Exception as ex:  # noqa: BLE001
            log("auto_adopt_error", symbol=sym, error=str(ex)[:160])
    if done:
        alert("auto", "ADOPT", "Your holdings now managed by the systems: " + "; ".join(done) + ". Release any of them in Live -> Holdings.",
              key=f"autoadopt:{day}")
    return done


def outside_exits(J, held, acc=None):
    """holdings the app doesn't manage whose system exit has ALREADY fired -> Sell rows (tap to sell; Auto sell never sells them)."""
    out = []
    for sym, q in held.items():
        if q <= 0 or is_etf(sym) or (sym in J and J[sym].get("state") in ("open", "pending", "exiting")):
            continue
        try:
            ss = system_state(sym)
        except Exception:  # noqa: BLE001
            continue
        if ss["system"] and ss["exited"]:
            d = str(ss.get("date") or "")[:10]
            out.append(dict(id=f"EXIT-OUT-{sym}", symbol=sym, system="Outside systems", side="SELL", order="LIMIT", when="when you choose",
                            ref=None, outside=True,
                            why=f"{'Momentum' if ss['system'] == 'Monthly ATH' else 'Trend 9/21'} exit already fired{(' ' + d) if d and d != 'NaT' else ''}"
                                f" - not in any system now. Tap Sell if you want out; the app never sells it by itself."))
    return out



class Release(BaseModel):
    symbol: str
    confirm: str


@app.post("/api/adopt/release")
def adopt_release(body: Release, _=Depends(auth)):
    sym = body.symbol.upper().strip()
    if body.confirm.strip().upper() != f"RELEASE {sym}":
        raise HTTPException(400, f'confirm must be "RELEASE {sym}"')
    J = journal(); e = J.get(sym)
    if not e or not e.get("adopted"):
        raise HTTPException(404, "not an adopted holding")
    if e.get("gtt_id"):
        try:
            broker.gtt_cancel(e["gtt_id"], sym); log("gtt_cancel", symbol=sym, gtt_id=e["gtt_id"])
        except Exception as ex:  # noqa: BLE001
            raise HTTPException(502, f"couldn't cancel the stop on Angel, nothing changed: {angel_msg(ex)}")
    J.pop(sym); save_journal(J); log("adopt_release", symbol=sym)
    return dict(ok=True, released=sym)


def flag_exits(J, held):
    """26 Nov 2026: Flags' tested exit - a daily close below the 21-day EMA -> sell next open. The nightly plan doesn't know
    who holds what, so the server checks its own Flag trades on Angel's daily candles."""
    out = []
    for sym, e in J.items():
        if sym.startswith("_") or e.get("system") != "Flag breakout" or e.get("state") != "open" or held.get(sym, 0) <= 0:
            continue
        try:
            r = chart_read(sym)
        except Exception:  # noqa: BLE001
            continue
        if r.get("close") and r.get("ema21") and r["close"] < r["ema21"]:
            out.append(dict(id=f"EXIT-FL-{sym}", symbol=sym, system="Flag breakout", side="SELL", order="LIMIT", when="next open", ref=r["close"],
                            why=f"daily close {r['close']:,.2f} below the 21-day EMA {r['ema21']:,.2f}"))
    return out


def gold_row(J, AL, cap, ltp):
    """26 Nov 2026 (Amritpal: "Yes" - make gold automatable, New mix gold 10%): a buy row for GOLDBEES when the Gold sleeve (the
    app's own Gold trade, not ETFs you hold yourself) is under GOLD_BAND of your % of capital; sized up to the target. No stop."""
    pct = float(AL.get("gd", 0) or 0)
    if pct <= 0 or not cap:
        return None
    e = J.get(GOLD_SYM) or {}
    mine = e.get("system") == "Gold"
    if e and not mine and e.get("state") in ("open", "pending", "exiting"):
        return None                                      # GOLDBEES is already in another system's trade
    px = float(ltp.get(GOLD_SYM) or 0)
    if not px:
        try:
            px = float(chart_read(GOLD_SYM).get("close") or 0)
        except Exception:  # noqa: BLE001
            px = 0.0
    if px <= 0:
        return None
    tgt = pct / 100 * cap; cur = (int(e.get("qty") or 0) * px) if mine and e.get("state") == "open" else 0.0
    base = dict(id=f"GD-{GOLD_SYM}-{ist_now().date().isoformat()}", symbol=GOLD_SYM, name="Gold ETF", system="Gold", bucket="gd", kind="GOLD",
                side="BUY", order="LIMIT", when="next open", tier="swing", price=round(px * 1.01, 2), ref=round(px, 2), stop=None, risk_pct=None,
                exit_rule="held as a hedge at your % of capital; topped up below 85% of it; never sold by the app",
                note=f"Gold {pct:g}% of capital = {tgt:,.0f}; the sleeve holds {cur:,.0f}", score=0, surv=False, risk_amt=None)
    if mine and (e.get("state") in ("pending", "exiting") or e.get("topup")):
        return dict(base, qty=0, value=0, skip="order sent - waiting for the fill")
    if cur >= GOLD_BAND * tgt:
        return None
    q = math.floor(min(tgt - cur, MAX_ORDER_VALUE, MAX_POS_PCT * cap) / (px * 1.01))
    if q <= 0:
        return None
    return dict(base, qty=q, value=round(q * px * 1.01, 0), skip="")


def adopted_exits(J, held):
    """sell signals for adopted holdings (the nightly plan only knows the scan's own stocks)."""
    out = []
    for sym, e in J.items():
        if sym.startswith("_") or not e.get("adopted") or e.get("state") != "open" or held.get(sym, 0) <= 0:
            continue
        try:
            r = chart_read(sym)
        except Exception:  # noqa: BLE001
            continue
        cl = r["close"]
        if e["system"] == "Monthly ATH" and r["sma30"] and r.get("week_close") and r["week_close"] < r["sma30"]:
            out.append(dict(id=f"EXIT-ADOPT-{sym}", symbol=sym, system=e["system"], side="SELL", order="LIMIT", when="next open", ref=cl,
                            why=f"week closed at {r['week_close']:,.2f}, below the 30-week SMA {r['sma30']:,.2f}"))
        if e["system"] == "Trend 9/21" and r["ema9"] and r["ema21"] and r["ema9"] < r["ema21"]:
            out.append(dict(id=f"EXIT-ADOPT-{sym}", symbol=sym, system=e["system"], side="SELL", order="LIMIT", when="next open", ref=cl,
                            why="daily close with EMA 9 below EMA 21"))
    return out


# ------------------------------------------------------------------ swap stalled holdings (15 Dec 2026)
# Amritpal: "How can we remove opportunity cost from holdings? the stocks that are barely moving need to be exited and replaced with
# fresh stocks that are coming up on various systems" -> tested -> "Implement swap rule live". When a Monthly ATH / Trend 9/21 buy is
# held back only because that book's slots are full, the 09:16 system sells also sell that book's most stalled holding (held at least
# `weeks`, up less than `pct` % from its entry; one in an industry under its 30-week average first, then the smallest gain) and the
# signal takes the slot at 09:20. Only stocks the app bought for those systems; your settings live on this server (data/swap.json).
SWAP_SYS = ("Monthly ATH", "Trend 9/21")
SWAP_FILE = os.path.join(DATA, "swap.json")
_ALIGN = {"t": 0, "d": None}


def swap_cfg():
    try:
        d = json.load(open(SWAP_FILE))
    except Exception:  # noqa: BLE001
        d = {}
    return dict(on=bool(d.get("on")), weeks=d.get("weeks"), pct=d.get("pct"), at=d.get("at"))


def _align_weak():
    """industries under their 30-week average in tonight's Top-down scan (data/scan/align.json), and each stock's industry."""
    if _ALIGN["d"] is None or time.time() - _ALIGN["t"] > 3600:
        try:
            A = requests.get(PLAN_URL.rsplit("/", 1)[0] + "/align.json", timeout=30).json()
            weak = {r["name"] for r in A.get("industries") or [] if r.get("st") == "down"}
            ind = {k: (v[1] if isinstance(v, list) and len(v) > 1 else None) for k, v in (A.get("stocks") or {}).items()}
            _ALIGN.update(t=time.time(), d=(weak, ind))
        except Exception as ex:  # noqa: BLE001
            log("swap_align", error=str(ex)[:120]); _ALIGN.update(t=time.time(), d=(set(), {}))
    return _ALIGN["d"]


def swap_stalled(J, held, ltp, pool, weeks, pct, have=(), today=None):
    """holdings of `pool` that count as stalled: a Monthly ATH / Trend 9/21 buy of the app, held >= weeks, up < pct % from entry;
    weak industry (under its 30-week average) first, then the smallest gain."""
    today = today or ist_now().date(); weak, ind = _align_weak(); c = []
    for s_ in pool:
        e_ = J.get(s_) or {}
        if s_ in have or e_.get("system") not in SWAP_SYS or e_.get("adopted") or e_.get("state") != "open" or held.get(s_, 0) <= 0:
            continue
        try:
            since = date.fromisoformat(str(e_.get("since") or "")[:10])
        except Exception:  # noqa: BLE001
            continue
        wk = (today - since).days / 7.0; ent = float(e_.get("entry") or 0); px = float(ltp.get(s_) or 0)
        if wk < float(weeks) or ent <= 0 or px <= 0:
            continue
        g = (px / ent - 1) * 100
        if g >= float(pct):
            continue
        c.append(dict(symbol=s_, weeks=wk, gain=g, weak=ind.get(s_) in weak, ind=ind.get(s_), px=px, entry=ent, since=str(e_.get("since"))[:10], system=e_["system"]))
    return sorted(c, key=lambda x: (not x["weak"], x["gain"]))


def swap_plan(rows, J, held, ltp, sw_open, ath_open, have, today=None, bk_n=0, cash_av=None):
    """-> swap exits to add to the sells; rows held back only for a full slot are cleared to buy (note says which holding makes room).
    17 Dec 2026 (Amritpal: "with 98k we can swap shares which are halted" -> "Ok"): a Monthly ATH / Trend 9/21 buy held back only for
    CASH ("not enough cash" / "no idle cash") also swaps out the most stalled Momentum / 9/21 holding (same book first, then the other),
    when 80% of that sale plus the cash on hand covers the buy. Tested 16 Dec (claude/swap-for-cash-blocked-buys-test.md): in one shared
    pool a full book and no cash are the same block, and swapping into Momentum / 9/21 buys paid (+14.5% vs +3.9%); other systems no.
    cash_av = {False: cash for Momentum buys, True: cash for 9/21 buys (after the Momentum reserve)}."""
    cfg = swap_cfg()
    if not cfg["on"] or not cfg.get("weeks") or cfg.get("pct") is None:
        return []
    out = []
    stalled = lambda pool: swap_stalled(J, held, ltp, pool, cfg["weeks"], cfg["pct"], have, today)     # noqa: E731
    pools = {False: stalled(ath_open), True: stalled(sw_open)}
    # 16 Dec 2026 (live: DCBBANK swapped for DRREDDY, but the Momentum book held far more than its 13 places, so the sale opened no
    # place, DRREDDY stayed blocked and the next morning would have sold ZYDUSLIFE for the same buy): a swap must OPEN a place -
    # only when the book holds exactly its number of places (after earlier swaps in this pass). Over-full books are left alone.
    cap_ = {False: (len(ath_open) + bk_n, picks()), True: (len(sw_open), SWING_MAX)}; done_ = {False: 0, True: 0}     # a basket = 1 place
    cav = dict(cash_av or {}); spent = [0.0]
    for r in rows:
        sk = r.get("skip") or ""
        if r.get("system") not in SWAP_SYS or (r.get("qty_full") or 0) <= 0:
            continue
        if sk == "not enough cash" or sk.startswith("no idle cash"):
            if cash_av is None:
                continue
            sw_ = r.get("system") != "Monthly ATH"
            need = float(r.get("value_full") or 0); avail = max(0.0, float(cav.get(sw_, 0)) - spent[0])
            pick = None
            for b_ in (sw_, not sw_):
                for x in pools[b_]:
                    if 0.8 * x["px"] * held.get(x["symbol"], 0) + avail >= need > 0:
                        pick = (b_, x); break
                if pick:
                    break
            if not pick:
                continue
            b_, x = pick; pools[b_].remove(x); have.add(x["symbol"])
            spent[0] += max(0.0, need - 0.8 * x["px"] * held.get(x["symbol"], 0))
            why = (f"swap for cash: held {x['weeks']:.0f} weeks, {x['gain']:+.1f}% from entry{' (its industry is under its 30-week average)' if x['weak'] else ''}"
                   f" - its sale pays for {r['symbol']} ({r.get('system')})")
            out.append(dict(id=f"EXIT-SWAP-{x['symbol']}", symbol=x["symbol"], system=x["system"], side="SELL", order="LIMIT", when="next open",
                            ref=x["px"], why=why, swap_for=r["symbol"], qty=held.get(x["symbol"], 0)))
            r["skip"] = ""; r["qty"], r["value"], r["risk_amt"] = r["qty_full"], r["value_full"], r["risk_full"]
            r["swap_out"] = x["symbol"]; r["note"] = (r.get("note") or "") + f" · paid for by selling {x['symbol']} (swap for cash: sold at 09:16)"
            continue
        if not (sk.startswith("no free slot") or sk.startswith("no free swing slot")):
            continue
        sw_ = sk.startswith("no free swing slot"); cands = pools[sw_]
        if not cands:
            continue
        n_open, n_max = cap_[sw_]
        if n_open - done_[sw_] > n_max:
            r["note"] = (r.get("note") or "") + (f" · no swap: the book holds {n_open} stocks for {n_max} places, so selling one stalled stock"
                                                 f" would not open a place")
            continue
        done_[sw_] += 1
        x = cands.pop(0); have.add(x["symbol"])
        why = (f"swap: held {x['weeks']:.0f} weeks, {x['gain']:+.1f}% from entry{' (its industry is under its 30-week average)' if x['weak'] else ''}"
               f" - makes room for {r['symbol']} ({r.get('system')})")
        out.append(dict(id=f"EXIT-SWAP-{x['symbol']}", symbol=x["symbol"], system=x["system"], side="SELL", order="LIMIT", when="next open",
                        ref=x["px"], why=why, swap_for=r["symbol"], qty=held.get(x["symbol"], 0)))
        r["skip"] = ""; r["qty"], r["value"], r["risk_amt"] = r["qty_full"], r["value_full"], r["risk_full"]
        r["swap_out"] = x["symbol"]; r["note"] = (r.get("note") or "") + f" · takes the slot of {x['symbol']} (swap: sold at 09:16)"
    if out:
        log("swap_plan", swaps=[(o["symbol"], o["swap_for"]) for o in out])
    return out



class SwapSet(BaseModel):
    on: bool
    weeks: float | None = None
    pct: float | None = None
    password: str = ""
    confirm: str = ""


@app.get("/api/swap")
def swap_get(_=Depends(auth)):
    return swap_cfg()


@app.post("/api/swap")
def swap_set(body: SwapSet, request: Request, _=Depends(auth)):
    """ON needs the app password + typing SWAP (it sells holdings); OFF is one tap."""
    d = swap_cfg()
    if body.on:
        ip = request.client.host if request.client else "?"; n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "SWAP":
            raise HTTPException(400, "type SWAP to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
        if not (body.weeks and 1 <= body.weeks <= 52) or body.pct is None or not (-50 <= body.pct <= 100):
            raise HTTPException(400, "set the weeks (1-52) and the % (-50 to 100)")
        d.update(weeks=float(body.weeks), pct=float(body.pct))
    d.update(on=bool(body.on), at=ist_now().isoformat(timespec="seconds"))
    tmp = SWAP_FILE + ".tmp"; json.dump(d, open(tmp, "w")); os.replace(tmp, SWAP_FILE)
    log("swap_switch", on=d["on"], weeks=d.get("weeks"), pct=d.get("pct"))
    return d


@app.get("/api/swap/preview")
def swap_preview(weeks: float | None = None, pct: float | None = None, _=Depends(auth)):
    """15 Dec 2026 (Amritpal: "It should show me stocks that are triggering for a swap"): the holdings that count as stalled now and the
    held-back buy each would make room for at the next session (the same pairing the 09:16 sells use). Works with the switch off too,
    using the weeks / % typed in the app."""
    cfg = swap_cfg(); w = weeks if weeks else cfg.get("weeks"); p_ = pct if pct is not None else cfg.get("pct")
    out = dict(on=cfg["on"], weeks=w, pct=p_, stalled=[], waiting=[])
    if not w or p_ is None:
        return out
    S = sized(account_cached(120)); J = journal(); held = S.get("held") or {}
    ltp = {h["symbol"]: h.get("ltp") for h in S.get("holdings") or []}
    have = {x["symbol"] for x in S.get("exits") or [] if not str(x.get("id", "")).startswith("EXIT-SWAP")}
    sw_sys = {"Trend 9/21"}
    books = {b: swap_stalled(J, held, ltp, [s_ for s_ in J if not s_.startswith("_") and ((J[s_].get("system") in sw_sys) == b)], w, p_, have) for b in (False, True)}
    for b, L in books.items():
        for x in L:
            x["book"] = "Trend 9/21" if b else "Momentum"
    BN = S.get("books_n") or {}; out["books"] = BN; used = {False: 0, True: 0}
    for r in S.get("rows") or []:
        sk = r.get("skip") or ""
        if r.get("system") not in SWAP_SYS or not (r.get("swap_out") or sk.startswith("no free slot") or sk.startswith("no free swing slot")):
            continue
        b = r.get("tier") == "swing" or sk.startswith("no free swing slot")
        n_open, n_max = BN.get("Trend 9/21" if b else "Momentum", [0, 99])
        if not r.get("swap_out") and n_open - used[b] > n_max:          # 16 Dec 2026: an over-full book - a swap would not open a place
            out["waiting"].append(dict(symbol=r["symbol"], system=r.get("system"), why=f"the book holds {n_open} stocks for {n_max} places"))
            continue
        used[b] += 1
        L = books[b]; x = next((y for y in L if not y.get("for")), None)
        if x:
            x["for"] = r["symbol"]; x["for_system"] = r.get("system")
        else:
            out["waiting"].append(dict(symbol=r["symbol"], system=r.get("system")))
    out["stalled"] = books[False] + books[True]
    return out


@app.get("/api/basket5")
def basket5_get(_=Depends(auth)):
    """3 Dec 2026: the Live / Paper switch and capital per market for the 5-stock baskets (A = group baskets on breakout, B = market
    top 5 always held). Stage 1 only stores the choice - no orders are placed from it yet."""
    try:
        return json.load(open(os.path.join(DATA, "basket5.json")))
    except Exception:  # noqa: BLE001
        return {}


class B5Body(BaseModel):
    market: str
    basket: str
    on: bool
    capital: float = 0.0
    risk: float = 1.0
    password: str = ""
    confirm: str = ""


@app.post("/api/basket5")
def basket5_set(body: B5Body, request: Request, _=Depends(auth)):
    mk, bk = body.market.upper(), body.basket.upper()
    if mk not in ("NSE", "US", "ASX", "UK") or bk not in ("A", "B"):
        raise HTTPException(400, "unknown market / basket")
    if body.on and mk == "UK":
        raise HTTPException(400, "UK baskets are paper only (no broker connected)")
    if body.on and body.capital <= 0:
        raise HTTPException(400, "enter a capital amount")
    if body.on and mk == "NSE" and bk == "A":            # 3 Dec 2026: India ON = automatic GTT baskets on Angel -> same lock as Automation
        ip = request.client.host if request.client else "?"; n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "AUTO":
            raise HTTPException(400, "type AUTO to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
        if not (0 < body.risk <= 3):
            raise HTTPException(400, "risk must be up to 3%")
    p = os.path.join(DATA, "basket5.json")
    try:
        d = json.load(open(p))
    except Exception:  # noqa: BLE001
        d = {}
    prev = d.get(mk, {}).get(bk) or {}
    d.setdefault(mk, {})[bk] = dict(prev, on=bool(body.on), capital=float(body.capital or prev.get("capital") or 0),
                                     risk=float(body.risk or prev.get("risk") or 1.0), at=ist_now().isoformat(timespec="seconds"))
    tmp = p + ".tmp"; json.dump(d, open(tmp, "w")); os.replace(tmp, p)
    log("basket5_switch", market=mk, basket=bk, on=body.on, capital=body.capital)
    return d


# 3 Dec 2026 (Amritpal: "I want auto push button where app places the order live of baskets in the basket feature of angel" ->
# "with GTT"; chose: Buy-now baskets only, GTT stop + basket exit, a button per basket card). Angel's API has no basket list, so a
# basket goes on Angel as one GTT buy per stock (+0.15% above the price, limit +1%), sized from your capital and risk on the
# basket's stop. After a fill the usual protective GTT stop goes on at the basket's risk % below the entry; when the basket's own
# system exits (its row in the nightly scan is no longer in a trade) every stock bought for it is listed as a sell (basket_exits).
BASKET_URL = ENV.get("BASKET_URL", "https://raw.githubusercontent.com/drsinghap81/blank-app/main/data/scan/strength_baskets.json")
_bsk = {"t": 0, "d": None}


def basket_json():
    if time.time() - _bsk["t"] > 300 or _bsk["d"] is None:
        r = requests.get(BASKET_URL, timeout=30); r.raise_for_status(); _bsk.update(t=time.time(), d=r.json())
    return _bsk["d"]


def basket_exits(J, held):
    out = []; ent = [(s_, e) for s_, e in J.items() if not s_.startswith("_") and e.get("kind") == "BASKET" and e.get("state") == "open" and held.get(s_, 0) > 0]
    if not ent:
        return out
    try:
        rows = {r["id"]: r for r in basket_json().get("rows") or []}
    except Exception:  # noqa: BLE001
        return out
    for sym, e in ent:
        r = rows.get(e.get("basket"))
        if r and r.get("state") == "live":
            continue
        why = "the basket left the scan" if not r else f"the basket's {e.get('basket_system') or 'system'} exit fired (basket no longer in a trade)"
        out.append(dict(id=f"EXIT-BK-{sym}", symbol=sym, system="Basket", side="SELL", order="LIMIT", when="next open",
                        ref=float((r or {}).get("close") or 0) or None, why=f"{e.get('basket_name') or 'basket'}: {why}"))
    return out


_B5L = {"t": 0, "d": None}


@app.get("/api/basket5/live")
def basket5_live(_=Depends(auth)):
    """3 Dec 2026 (Amritpal: "Not showing live percentage up on card"): live move of each India basket on the page (buy now, in a
    trade, near / setting up): members' Angel prices vs the scan's closes (equal weight, as the line) -> basket now, today, vs entry /
    trigger. One market-data call for up to 50 stocks; cached 30 s."""
    if _B5L["d"] is not None and time.time() - _B5L["t"] < 30:
        return _B5L["d"]
    rows = [r for r in basket_json().get("rows") or [] if r.get("variant") in B5_AUTO_VARIANTS and r.get("state") in ("live", "wait")]
    syms = sorted({m for r in rows for m in (r.get("members") or [])[:5]})[:150]
    Q = {}
    for i in range(0, len(syms), 50):
        try:
            Q.update(broker.quotes(syms[i:i + 50]))
        except Exception as ex:  # noqa: BLE001
            log("basket5_live", error=str(ex)[:120])
    out = {}
    for r in rows:
        mem = [(m, px) for m, px in zip((r.get("members") or [])[:5], (r.get("px") or [])[:5]) if px and (Q.get(m) or {}).get("ltp")]
        if not mem:
            continue
        since = sum(Q[m]["ltp"] / px for m, px in mem) / len(mem)
        today = sum(Q[m]["ltp"] / Q[m]["prev"] for m, _ in mem if Q[m].get("prev")) / max(1, sum(1 for m, _ in mem if Q[m].get("prev")))
        now = float(r["close"]) * since; ref = r.get("entry") if r["state"] == "live" else r.get("trigger")
        out[r["id"]] = dict(now=round(now, 2), today_pct=round((today - 1) * 100, 2), since_pct=round((since - 1) * 100, 2),
                            vs_ref_pct=round((now / float(ref) - 1) * 100, 2) if ref else None, ref=ref, state=r["state"],
                            members={m: round((Q[m]["ltp"] / Q[m]["prev"] - 1) * 100, 2) for m, _ in mem if Q[m].get("prev")})
    res = dict(market_open=market_open(), ist=ist_now().isoformat(timespec="seconds"), rows=out)
    _B5L.update(t=time.time(), d=res)
    return res


BASKET_AMT = float(ENV.get("BASKET_AMT", "60000")); BASKET_MAXLOSS = float(ENV.get("BASKET_MAXLOSS", "7500"))


class BasketPush(BaseModel):
    id: str
    capital: float
    risk: float = 1.0
    confirm: str = ""


# 18 Dec 2026 (Amritpal, RELIANCE + APOLLOHOSP bought by "Nifty 500 Multicap Infrastructure 50:30:20" - the same 5 leaders as the
# "Nifty Infrastructure" basket already held, so the buy only filled in that basket at double money a stock -> "Yes"): a basket with
# BASKET_OVERLAP (3) or more of its 5 members already held for another open basket is skipped.
BASKET_OVERLAP = 3


def _basket_overlap(r, J=None):
    J = journal() if J is None else J
    mem = list(r.get("members") or [])[:5]
    hit = [m for m in mem if isinstance(J.get(m), dict) and J[m].get("kind") == "BASKET" and J[m].get("basket") != r.get("id")]
    names = sorted({J[m].get("basket_name") or J[m].get("basket") for m in hit})
    return hit, names


def _basket_plan(body):
    J0 = basket_json(); r = next((x for x in J0.get("rows") or [] if x.get("id") == body.id), None)
    if not r:
        raise HTTPException(404, "basket not in tonight's scan")
    hit, names = _basket_overlap(r)
    if len(hit) >= BASKET_OVERLAP:
        raise HTTPException(409, f"{len(hit)} of its 5 stocks ({', '.join(hit)}) are already held for the open basket {' / '.join(names)} - same stocks, skipped")
    if not (r.get("state") == "live" and r.get("buy_now")):
        raise HTTPException(400, "only baskets in 'Buy now' can be pushed (broken out, within -3% / +5% of the entry)")
    rp = float(r.get("risk_pct") or 0)
    if rp <= 0:
        raise HTTPException(400, "no stop level for this basket")
    if body.capital <= 0 or not (0 < body.risk <= 3):
        raise HTTPException(400, "enter your capital and a risk of up to 3%")
    acc = account_cached(); cash = float(acc.get("cash") or 0)
    # 16 Dec 2026 (Amritpal: equal money per basket; claude/basket-sizing-equal-money-vs-risk-test.md: tight-stop baskets did worst,
    # equal-risk sizing gave them the most money): the same amount per basket (BASKET_AMT, default Rs 60k), less only when its stop is so
    # far that the basket could lose more than BASKET_MAXLOSS (Rs 7,500); never above 20% of the basket capital or the cash. Stops unchanged.
    b5 = (_b5_cfg().get("NSE") or {}).get("A") or {}
    per_b = float(b5.get("per_basket") or BASKET_AMT); maxloss = float(b5.get("max_loss") or BASKET_MAXLOSS)
    amt = min(per_b, maxloss / (rp / 100), body.capital * 0.2, cash)
    J = journal(); held = held_map(acc)
    mem = list(r.get("members") or [])[:5]; legs = []
    for m in mem:
        leg = dict(symbol=m)
        if held.get(m, 0) > 0 or (m in J and J[m].get("state") in ("open", "pending", "exiting")):
            legs.append(dict(leg, skip="already held or in another trade")); continue
        try:
            lt = float(broker.ltp(m) or 0)
        except Exception:  # noqa: BLE001
            lt = 0.0
        if lt <= 0:
            legs.append(dict(leg, skip="no price from Angel")); continue
        legs.append(dict(leg, ltp=lt, trigger=round(lt * 1.0015, 2), limit=round(lt * 1.01, 2), skip=""))
    go = [g for g in legs if not g["skip"]]
    per = amt / max(1, len(go))                       # a skipped member's share goes to the members bought
    for g in go:
        g["qty"] = int(min(per, MAX_ORDER_VALUE) // g["limit"])
    # whole shares: then add one share at a time to the member furthest below its share, while the basket stays within 2% of the amount
    while True:
        tot = sum(g["qty"] * g["limit"] for g in go)
        c = [g for g in go if tot + g["limit"] <= amt * 1.02 and (g["qty"] + 1) * g["limit"] <= MAX_ORDER_VALUE]
        if not c:
            break
        g = min(c, key=lambda g: (g["qty"] + 1) * g["limit"] - per); g["qty"] += 1
    for g in go:
        if g["qty"] < 1:
            g["skip"] = f"one share ({g['limit']:,.2f}) is more than its share of the basket ({per:,.0f})"; continue
        g.update(value=round(g["qty"] * g["limit"], 0), stop=round(g["trigger"] * (1 - rp / 100), 2))
    return r, rp, amt, legs


@app.post("/api/basket5/preview")
def basket5_preview(body: BasketPush, _=Depends(auth)):
    r, rp, amt, legs = _basket_plan(body); n = sum(1 for g in legs if not g["skip"])
    return dict(mode="LIVE" if is_live() else "DRY RUN", basket=r["group"], system=r.get("system"), risk_pct=rp, amount=round(amt, 0), legs=legs,
                confirm=f"PUSH {n} GTT", note="GTT buys +0.15% above today's price (limit +1%); after each fill a GTT stop "
                f"{rp:.1f}% below; the app lists all of them as sells when the basket's system exits.")


def _b5_cfg():
    try:
        return json.load(open(os.path.join(DATA, "basket5.json")))
    except Exception:  # noqa: BLE001
        return {}


def _b5_mark(bid, day):
    p = os.path.join(DATA, "basket5.json"); d = _b5_cfg(); a = d.setdefault("NSE", {}).setdefault("A", {})
    pu = a.setdefault("pushed", {}); pu[bid] = day
    a["pushed"] = dict(sorted(pu.items(), key=lambda kv: kv[1])[-60:])
    tmp = p + ".tmp"; json.dump(d, open(tmp, "w")); os.replace(tmp, p)


@app.post("/api/basket5/push")
def basket5_push(body: BasketPush, _=Depends(auth)):
    r, rp, amt, legs = _basket_plan(body); go = [g for g in legs if not g["skip"]]
    if r["id"] in ((_b5_cfg().get("NSE") or {}).get("A") or {}).get("pushed", {}):
        raise HTTPException(409, "this basket's GTTs were already placed")
    if not go:
        raise HTTPException(400, "nothing to send: " + "; ".join(f"{g['symbol']} {g['skip']}" for g in legs))
    if body.confirm.strip().upper() != f"PUSH {len(go)} GTT":
        raise HTTPException(400, f'confirm must be "PUSH {len(go)} GTT"')
    done = today_log(); n_today = len([x for x in done if x.get("kind") in ("order", "gtt_buy")])
    if n_today + len(go) > MAX_ORDERS_DAY:
        raise HTTPException(429, f"daily limit of {MAX_ORDERS_DAY} orders: {n_today} sent today")
    if not is_live():
        log("dry", basket=r["id"], legs=go)
        return dict(ok=True, mode="DRY RUN", sent=False, legs=legs, msg="Dry run: these GTTs would be placed. Switch to Live orders to send for real.")
    t = ist_now(); J = journal(); out = []
    for g in go:
        sym = g["symbol"]
        try:
            gid, gp = broker.gtt_buy(sym, g["qty"], g["trigger"], g["limit"])
        except Exception as e:  # noqa: BLE001
            log("order_error", symbol=sym, basket=r["id"], error=str(e)[:200]); out.append(dict(g, sent=False, error=angel_msg(e))); continue
        log("gtt_buy", symbol=sym, qty=g["qty"], gtt_id=gid, basket=r["id"], trigger=g["trigger"])
        J[sym] = dict(since=t.date().isoformat(), system="Basket", kind="BASKET", basket=r["id"], basket_name=r.get("group"), basket_system=r.get("system"),
                      stop=g["stop"], entry=g["trigger"], qty=g["qty"], order_id=None, gtt_buy_id=gid, state="pending")
        out.append(dict(g, sent=True, gtt_id=gid))
    save_journal(J); _acc["d"] = None; _OB["d"] = None
    ok = sum(1 for o in out if o.get("sent"))
    if ok:
        _b5_mark(r["id"], t.date().isoformat())
    alert("basket", r["id"], f"Basket {r.get('group')}: {ok} of {len(go)} GTT buys placed on Angel.", key=f"bk:{r['id']}:{t.date()}")
    return dict(ok=ok > 0, mode="LIVE", sent=ok > 0, legs=out, msg=f"{ok} of {len(go)} GTT buys placed on Angel. Each gets its GTT stop "
                f"{rp:.1f}% below after it fills; when the basket's system exits they are listed as sells.")


@app.get("/api/add_levels")
def add_levels_get(_=Depends(auth)):
    return add_levels_load()


@app.post("/api/add_levels")
def add_levels_now(_=Depends(auth)):
    return add_levels(force=True)


@app.post("/api/trail")
def trail_now(_=Depends(auth)):
    return dict(results=trail(force=True), gap_pct=TRAIL_GAP * 100)


@app.post("/api/protect")
def protect_now(_=Depends(auth)):
    return dict(results=retry_protect())


def trades_view(J, acc):
    ltp = {h["symbol"]: h.get("ltp") for h in acc["holdings"]}
    # 22 Nov 2026 (Amritpal's Angel screen: invested 19,14,187, gain +11,708 vs the app's -939): open trades use Angel's own average
    # buy price and quantity when the stock is in holdings, not the plan's order price (fills differ from the limit / trigger)
    hav = {h["symbol"]: (h.get("avg"), h.get("qty")) for h in acc["holdings"] if h.get("avg")}
    out = []
    for sym, e in J.items():
        if sym.startswith("_"):
            continue
        px = ltp.get(sym); R = None
        if px and e.get("stop") and e.get("entry") and e["entry"] > e["stop"]:
            R = round((px - e["entry"]) / (e["entry"] - e["stop"]), 2)
        out.append(dict(symbol=sym, system=e.get("system"), state=e.get("state", "open"), qty=e.get("qty"), entry=e.get("entry"),
                        stop=e.get("stop"), ltp=px, R=R, since=e.get("since"), gtt_trigger=e.get("gtt_trigger"), gtt_id=e.get("gtt_id"), target=e.get("target"), oco=bool(e.get("oco")), oco_error=e.get("oco_error"), kind=e.get("kind"),
                        gtt_error=e.get("gtt_error"), order_status=e.get("order_status"), trail_prev=e.get("trail_prev"),
                        trail_level=e.get("trail_level"), trail_at=e.get("trail_at")))
    done = sorted((J.get("_done") or {}).items(), key=lambda kv: kv[1].get("ended", ""), reverse=True)[:5]
    recent = [dict(symbol=k.split(":")[0], state=v.get("state"), ended=v.get("ended"), entry=v.get("entry"), exit=v.get("exit"), text=v.get("text")) for k, v in done]
    return out, recent


def perf_view(J, acc):
    """Return on everything sent from the app: open trades at today's price plus closed trades at their exit (before costs)."""
    ltp = {h["symbol"]: h.get("ltp") for h in acc["holdings"]}
    # 22 Nov 2026 (Amritpal's Angel screen: invested 19,14,187, gain +11,708 vs the app's -939): open trades use Angel's own average
    # buy price and quantity when the stock is in holdings, not the plan's order price (fills differ from the limit / trigger)
    hav = {h["symbol"]: (h.get("avg"), h.get("qty")) for h in acc["holdings"] if h.get("avg")}
    o = dict(n=0, cost=0.0, value=0.0); c = dict(n=0, cost=0.0, pnl=0.0, wins=0); sysd = {}; first = None
    def add(sy, cost, pnl):
        d = sysd.setdefault(sy or "Other", dict(cost=0.0, pnl=0.0, n=0)); d["cost"] += cost; d["pnl"] += pnl; d["n"] += 1
    for sym, e in J.items():
        if sym.startswith("_") or e.get("state", "open") != "open" or not (e.get("qty") and e.get("entry")):
            continue
        q, en = e["qty"], e.get("adopt_px") or e["entry"]; px = ltp.get(sym) or en
        if not e.get("adopt_px") and sym in hav:
            en = hav[sym][0]; q = min(q, hav[sym][1] or q)
        o["n"] += 1; o["cost"] += q * en; o["value"] += q * px; add(e.get("system"), q * en, q * (px - en))
        first = min(first or e.get("since") or "9", e.get("since") or "9")
    openj = {s for s, e in J.items() if not s.startswith("_") and e.get("state", "open") == "open"}; closed_list = []
    for k, e in (J.get("_done") or {}).items():
        if not (e.get("exit") and e.get("entry") and e.get("qty")):
            continue          # rejected or cancelled orders never filled
        sym = k.split(":")[0]
        # 22 Nov 2026 (Amritpal: "it still says loss booked" - nothing was sold): a trade the journal closed but whose shares are still
        # in Angel holdings was not sold - count it as open at Angel's price, not as a booked loss
        if sym in hav and sym not in openj and (hav[sym][1] or 0) > 0:
            q = min(e["qty"], hav[sym][1]); en = hav[sym][0]; px = ltp.get(sym) or en
            o["n"] += 1; o["cost"] += q * en; o["value"] += q * px; add(e.get("system"), q * en, q * (px - en)); openj.add(sym)
            first = min(first or e.get("since") or "9", e.get("since") or "9"); continue
        q, en = e["qty"], e.get("adopt_px") or e["entry"]; pnl = q * (e["exit"] - en)
        c["n"] += 1; c["cost"] += q * en; c["pnl"] += pnl; c["wins"] += pnl > 0; add(e.get("system"), q * en, pnl)
        closed_list.append(dict(key=k, symbol=sym, system=e.get("system"), qty=q, entry=round(en, 2), exit=round(e["exit"], 2), pnl=round(pnl, 2), ended=e.get("ended"), state=e.get("state"),
                                est=bool(e.get("est")) or e.get("state") == "stopped or sold outside the app"))
        first = min(first or e.get("since") or "9", e.get("since") or "9")
    o["pnl"] = o["value"] - o["cost"]; tot = o["pnl"] + c["pnl"]; cost = o["cost"] + c["cost"]
    r2 = lambda x: round(x, 2)
    return dict(open=dict(n=o["n"], cost=r2(o["cost"]), value=r2(o["value"]), pnl=r2(o["pnl"])),
                closed=dict(n=c["n"], cost=r2(c["cost"]), pnl=r2(c["pnl"]), wins=c["wins"], trades=closed_list[-20:]),
                total_pnl=r2(tot), total_pct=r2(tot / cost * 100) if cost else None, since=None if first == "9" else first,
                systems=[dict(system=k, n=v["n"], pnl=r2(v["pnl"]), pct=r2(v["pnl"] / v["cost"] * 100) if v["cost"] else None) for k, v in sysd.items()])


_acc = {"t": 0, "d": None}


def account_cached(max_age=5):
    """one Angel account read per few seconds (Angel rate-limits holdings / funds calls)."""
    if _acc["d"] is None or time.time() - _acc["t"] > max_age:
        _acc.update(d=broker.account(), t=time.time())
    return _acc["d"]


ANGEL_WHY = {"AB4036": "this stock is on the exchange's surveillance (cautionary) list: every order needs your own consent tap in "
                       "Angel's app or web, which no API can give. Place it in the Angel app (the app shows the exact order); once it "
                       "fills, Sync adds it to your trades and puts the protective stop on.",
             "AB1007": "Angel login session problem - try again in a minute.",
             "AB4008": "price outside the allowed band for today."}


SURV_DAYS = 30


def surv_path():
    return os.path.join(DATA, "surveillance.json")


def surv_load():
    """12 Nov 2026: stocks Angel refused with AB4036 (exchange surveillance list: each order needs your consent in
    Angel's own app/web, which an API cannot give). Remembered for SURV_DAYS so the app marks them 'place in Angel'
    up front instead of failing on Send; a fresh successful API order clears the mark."""
    try:
        D = json.load(open(surv_path()))
    except Exception:  # noqa: BLE001
        return {}
    cut = (ist_now().date() - timedelta(days=SURV_DAYS)).isoformat()
    return {k: v for k, v in D.items() if v >= cut}


def surv_mark(sym, on=True):
    D = surv_load()
    if on:
        D[sym] = ist_now().date().isoformat()
    else:
        D.pop(sym, None)
    try:
        json.dump(D, open(surv_path(), "w"))
    except Exception:  # noqa: BLE001
        pass


def is_surv_err(e):
    return "AB4036" in str(e) or "cautionary" in str(e).lower()


def angel_msg(e):
    m = str(e); code = re.search(r"\[(AB\d+)\]", m)
    return ANGEL_WHY.get(code.group(1), m) if code else m


def equity_log(value, pledge=0.0):
    """Account value (cash + holdings at today's price) once per day, for the app's equity curve; today's entry is overwritten.
    11 Nov 2026: cash stopped counting the margin from pledged shares; days logged before that are lowered once by the
    pledge margin so the curve and 'today' don't show a drop that never happened."""
    p = os.path.join(DATA, "equity.json")
    try:
        E = json.load(open(p))
    except Exception:  # noqa: BLE001
        E = {}
    d = ist_now().date().isoformat()
    if E.get("_basis") != "no-pledge":
        E = {k: (round(v - pledge, 2) if k < d and pledge else v) for k, v in E.items() if not k.startswith("_")}
        E["_basis"] = "no-pledge"; value = value or 0
        try:
            json.dump(E, open(p, "w"))
        except Exception:  # noqa: BLE001
            pass
    if value and E.get(d) != value:
        E[d] = value; E = dict(sorted(E.items())[-800:]); E["_basis"] = "no-pledge"
        try:
            json.dump(E, open(p, "w"))
        except Exception:  # noqa: BLE001
            pass
    return sorted((k, v) for k, v in E.items() if not k.startswith("_"))


# ------------------------------------------------------------------ morning check (22 Nov 2026)
# Amritpal: "1, 2 and all triggers worldwide". Tested (claude/morning-check-pulse-rotation-and-systems.md): skipping a new buy when
# its NSE basic industry OPENS below yesterday's close - 9/21 any stock 28.8%/yr vs 26.6%, worst fall -22.6% vs -26.1%; Pulse rotation
# worst fall -18.7% vs -35.9% (but -4 to -7 pts in the last 1-3 years). The pre-open auction (09:00-09:08) sets the open, so the
# check runs from 09:09. Rule rows (morning_rule = 9/21 any stock, Pulse rotation) wait for it and are skipped when the industry
# opened red, unless you override; every other India buy row only shows the reading. Not tested outside NSE.
MORNING_FROM, MORNING_UNTIL = (9, 9), (9, 40)


def _morning_path():
    return os.path.join(DATA, "morning.json")


def morning_state():
    try:
        M = json.load(open(_morning_path()))
    except Exception:  # noqa: BLE001
        M = {}
    return M if M.get("day") == ist_now().date().isoformat() else dict(day=ist_now().date().isoformat(), done=False, rows={}, ind={}, overrides=[])


def morning_check(force=False):
    t = ist_now(); M = morning_state()
    if M.get("done") and not force:
        return M
    hm = (t.hour, t.minute)
    if not force and (t.weekday() >= 5 or not (MORNING_FROM <= hm <= MORNING_UNTIL)):
        return M
    P = plan(); rows = [r for r in plan_rows(P) if r.get("ind_members")]
    mem = sorted({s for r in rows for s in r["ind_members"]})
    try:
        Q = broker.quotes(mem) if mem else {}
    except Exception as ex:  # noqa: BLE001
        log("morning_quotes", error=str(ex)[:200]); Q = {}
    gap = {}
    for r in rows:
        if r["ind"] in gap:
            continue
        g = []
        for s_ in r["ind_members"]:
            q = Q.get(s_) or {}
            o, pv = q.get("open") or 0, q.get("prev") or 0
            if o > 0 and pv > 0:
                g.append(o / pv - 1)
        if len(g) >= 3:
            gap[r["ind"]] = round(float(sum(g) / len(g)) * 100, 2)
    late = hm > MORNING_UNTIL or force
    if not gap and not late:
        return M                                           # opening prices not out yet - try again on the next loop
    out = {}
    for r in rows:
        gp = gap.get(r["ind"])
        out[r["id"]] = dict(symbol=r["symbol"], ind=r["ind"], gap=gp, rule=bool(r.get("morning_rule")),
                            ok=(gp is None or gp > 0))
    M.update(done=True, t=t.isoformat(timespec="seconds"), ind=gap, rows=out)
    json.dump(M, open(_morning_path(), "w"))
    rule = [x for x in out.values() if x["rule"]]
    if rule:
        bad = [x for x in rule if not x["ok"]]; good = [x for x in rule if x["ok"]]
        txt = (f"Morning check {t.strftime('%H:%M')}: " + (f"skip {len(bad)} - industry opened red: " + ", ".join(f"{x['symbol']} ({x['ind']} {x['gap']:+.2f}%)" for x in bad[:8]) + ". " if bad else "")
               + (f"OK to buy {len(good)}: " + ", ".join(x["symbol"] for x in good[:10]) + "." if good else ""))
        alert("morning", "", txt, key="morning:" + M["day"])
    log("morning_check", n=len(out), ind=len(gap))
    return M


@app.get("/api/morning")
def morning_get(_=Depends(auth)):
    return morning_state()


class MorningOv(BaseModel):
    id: str


@app.post("/api/morning/override")
def morning_override(body: MorningOv, _=Depends(auth)):
    """buy a rule row anyway today (your call against the tested rule)"""
    M = morning_state(); ov = set(M.get("overrides") or []); ov.add(body.id); M["overrides"] = sorted(ov)
    json.dump(M, open(_morning_path(), "w")); log("morning_override", id=body.id)
    return dict(ok=True, overrides=M["overrides"])


_SZ_T = {}


def sized(acc=None):
    _t = time.time()
    P = plan(); _SZ_T["plan"] = int((time.time() - _t) * 1000); _t = time.time()
    acc = acc or account_cached()
    J = sync(acc); _SZ_T["sync"] = int((time.time() - _t) * 1000); _t = time.time()
    G = guard(acc); _SZ_T["guard"] = int((time.time() - _t) * 1000)
    held = {h["symbol"]: h["qty"] for h in acc["holdings"] if h["qty"] > 0}
    held = held_map(acc, held)
    sys_open = [s for s in J if not s.startswith("_") and (held.get(s, 0) > 0 or J[s].get("state") == "pending")]
    # 5 Dec 2026: Angel's "net" includes the margin from pledged shares (7.69 L on a 19.5 L account with 6.33 L of F&O margin in use).
    # Size from what you own: ledger cash + holdings + today's delivery buys.
    acct = CAPITAL or max(0.0, float(acc.get("own_cash", acc.get("cash")) or 0) + float(acc.get("holdings_value") or 0) + float(acc.get("positions_value") or 0)) or acc["net"]
    try:
        app_cap = float(_picks_cfg().get("capital") or 0)
    except Exception:  # noqa: BLE001
        app_cap = 0.0
    cap = min(app_cap, acct) if app_cap > 0 and acct else acct      # capital set in the app, never above the account value
    N = picks(); RK = risk_now(); SR = swing_risk()
    sw_open = [s for s in sys_open if J[s].get("system") in ("9/21 trend", "Trend 9/21", "Breakout retest", "Bottom pattern", "VCP", "My pick", "Flag breakout",
                                                             "Weekly cup", "Daily cup", "2nd landing", "Weekly trendline")]
    AL = alloc(); ltp = {h["symbol"]: h.get("ltp") for h in acc["holdings"]}
    expo = {k: 0.0 for k in AL}
    for s_ in sys_open:
        b = SYS_BUCKET.get(J[s_].get("system"), "mom"); e_ = J[s_]
        expo[b] = expo.get(b, 0.0) + (held.get(s_, 0) or e_.get("qty") or 0) * float(ltp.get(s_) or e_.get("entry") or 0)
    room = {k: AL[k] / 100 * cap - expo.get(k, 0.0) for k in AL}
    pr_open = [s for s in sys_open if J[s].get("system") == "Pulse rotation"]          # Pulse rotation: its own 10 slots
    etf_open = [s for s in sys_open if J[s].get("system") == "ETF ATH"]                 # 6 Dec 2026: ETFs have their own 5 places
    fr_open = [s for s in sys_open if J[s].get("system") == "Factor rotation"]          # 13 Dec 2026: one index ETF, own place
    # 16 Dec 2026 (Amritpal: "baskets should count as 1 position each"): the stocks of one basket take ONE Momentum place together
    # (they were counted one place per stock: 14 basket stocks + 10 Monthly ATH = 24 of 13 places).
    bk_open = [s for s in sys_open if J[s].get("system") == "Basket"]
    bk_n = len({J[s].get("basket") or s for s in bk_open})
    ath_open = [s for s in sys_open if s not in sw_open and s not in pr_open and s not in etf_open and s not in fr_open and s not in bk_open]
    slots = max(0, N - len(ath_open) - bk_n); sw_slots = max(0, SWING_MAX - len(sw_open))
    cash = min(acc["cash"], float(acc.get("own_cash", acc["cash"])))     # 5 Dec 2026: option premium you owe back is not spendable cash
    rows = []; SV = surv_load()
    try:
        IG = gate_mode(_picks_cfg().get("idx_gate"))
    except Exception:  # noqa: BLE001
        IG = "off"
    for r in plan_rows(P):
        E = r.get("trigger") or r["price"]; stop = r["stop"]
        q = 0; why = ""
        if r.get("kind") == "WATCH" or not (r.get("order") or r.get("kind") in ("MY_GTT", "PR", "GOLD", "FR")):
            # 26 Nov 2026: watch-only plan rows (industry-lane skip, low breakout volume, waiting for a close) are never bought
            why = "watch only: " + (r.get("note") or "not a buy signal")[:140]
        elif r["symbol"] in held:
            why = "already held"
        elif IG == "trend" and r.get("bucket") == "mom" and r.get("idx_ok") is False:
            why = f"index gate: {r.get('idx_why') or 'market / size index not trending'}"
        elif IG == "rsi60" and r.get("bucket") == "mom" and r.get("rsi_ok") is False:
            why = f"RSI gate: {r.get('rsi_why') or 'weekly RSI under 60'}"
        elif r["symbol"] in J and J[r["symbol"]].get("state") == "pending":
            why = "order sent - waiting for the fill"
        elif r.get("bucket") == "fr" and E > 0:          # 13 Dec 2026: Factor rotation = your % of capital in one index ETF (no 10% stock cap)
            q = math.floor(min(AL.get("fr", 0) / 100 * cap, MAX_ORDER_VALUE) / E)
            if q <= 0:
                why = "Factor rotation is at 0% - tick it live in Auto or set a % in Systems & allocation" if AL.get("fr", 0) <= 0 else "too small for one unit"
        elif r.get("bucket") == "pr" and E > 0:          # 22 Nov 2026: equal weight = your Pulse rotation % / 10 a stock
            q = math.floor(min(AL.get("pr", 0) / 100 * cap / PR_N, MAX_POS_PCT * cap, MAX_ORDER_VALUE) / E)
            if q <= 0:
                why = "Pulse rotation is at 0% - set a small % in Systems & allocation to trade it" if AL.get("pr", 0) <= 0 else "too small for one share"
        elif stop and E > stop:
            q = math.floor(min((SR if r["tier"] == "swing" else RK) * cap / (E - stop), MAX_POS_PCT * cap / E, MAX_ORDER_VALUE / E))
        rows.append(dict(r, qty=max(0, q), value=round(max(0, q) * E, 0), risk_amt=round(max(0, q) * (E - stop), 0) if stop else None,
                         qty_full=max(0, q), value_full=round(max(0, q) * E, 0), risk_full=round(max(0, q) * (E - stop), 0) if stop else None,
                         pct_cap=round(max(0, q) * E / cap * 100, 1) if cap else None, skip=why, surv=r["symbol"] in SV))
    g_ = gold_row(J, AL, cap, ltp)
    if g_:
        rows.append(g_)
    # 22 Nov 2026 morning check: rule rows wait for the 09:09 reading, then skip when their industry opened red (unless overridden)
    try:
        M = morning_state(); tn = ist_now(); hmn = (tn.hour, tn.minute)
        for r in rows:
            mr = (M.get("rows") or {}).get(r["id"])
            if mr:
                r["morning"] = mr
            if not r.get("morning_rule") or r["skip"] or tn.weekday() >= 5:
                continue
            if r["id"] in (M.get("overrides") or []):
                r["note"] = (r.get("note") or "") + " · morning check overridden by you"
            elif not M.get("done") and hmn < MORNING_UNTIL and hmn >= (6, 0):
                r["skip"] = "waiting for the 09:09 morning check (industry's opening price)"
            elif mr and not mr["ok"]:
                r["skip"] = f"industry {mr['ind']} opened red ({mr['gap']:+.2f}%) - tested rule: skip today (Override in the row)"
    except Exception as ex:  # noqa: BLE001
        log("morning_apply", error=str(ex)[:200])
    # each row must fit your actual cash on its own (cut to cash, no token positions); rank order only adds a note
    # when the row would use cash / a slot that the higher-ranked rows would need if you bought them too
    left, used = cash, 0
    pr_left, pr_used = cash, 0
    sw_cash = max(0.0, cash - SWING_RESERVE * cap); sw_left, sw_used = sw_cash, 0
    taken = {}; etf_used = 0                                # 6 Dec 2026: one position per stock - a stock signalled by 2 systems is bought once
    for r in rows:
        if r["skip"] or r["qty"] <= 0:
            continue
        if r["symbol"] in taken:
            r["skip"] = f"also signalled by {taken[r['symbol']]} above - one position per stock"; continue
        taken[r["symbol"]] = r.get("system") or "another system"
        sw = r["tier"] == "swing"
        bk = r.get("bucket") or ("tf" if sw else "mom"); r["bucket"] = bk
        E0 = r.get("trigger") or r["price"]
        if bk == "gd":                                     # 26 Nov 2026: the gold hedge - its own target, no slot; cash only
            if r["value"] > left:
                q = math.floor(max(0.0, left) / E0)
                if q <= 0 or q < 0.25 * r["qty"]:
                    r["skip"] = "not enough cash"; continue
                r["qty"], r["value"] = q, round(q * E0, 0); r["note"] = r.get("note", "") + " · cut to your cash"
            r["pct_cap"] = round(r["qty"] * E0 / cap * 100, 1) if cap else None
            left -= r["value"]; continue
        if bk == "fr":                                     # 13 Dec 2026: one ETF at a time, its own room, cash only
            if fr_open:
                r["skip"] = "Factor rotation already holds %s - it is sold first when the pick changes" % fr_open[0]; continue
            if r["value"] > room.get("fr", 0) + 1:
                q = math.floor(max(0.0, room.get("fr", 0)) / E0)
                if q <= 0:
                    r["skip"] = "bucket full (Factor rotation max %g%% of capital)" % AL.get("fr", 0); continue
                r["qty"], r["value"] = q, round(q * E0, 0)
            if r["value"] > left:
                q = math.floor(max(0.0, left) / E0)
                if q <= 0 or q < 0.25 * r["qty"]:
                    r["skip"] = "not enough cash"; continue
                r["qty"], r["value"] = q, round(q * E0, 0); r["note"] = r.get("note", "") + " · cut to your cash"
            r["risk_amt"] = round(r["qty"] * (E0 - r["stop"]), 0) if r.get("stop") else None
            r["pct_cap"] = round(r["qty"] * E0 / cap * 100, 1) if cap else None
            left -= r["value"]; room["fr"] = room.get("fr", 0) - r["value"]; continue
        if bk == "pr":                                     # own slots (10) and room; no swing reserve / ATH slot rules
            if len(pr_open) + pr_used >= PR_N:
                r["skip"] = "Pulse rotation already holds %d stocks" % PR_N; continue
            if r["value"] > room.get("pr", 0) + 1:
                q = math.floor(max(0.0, room.get("pr", 0)) / E0)
                if q <= 0 or q < 0.25 * r["qty"]:
                    r["skip"] = "bucket full (Pulse rotation max %g%% of capital)" % AL.get("pr", 0); continue
                r["qty"], r["value"] = q, round(q * E0, 0)
            if r["value"] > pr_left:
                q = math.floor(max(0.0, pr_left) / E0)
                if q <= 0 or q < 0.25 * r["qty"]:
                    r["skip"] = "not enough cash"; continue
                r["qty"], r["value"] = q, round(q * E0, 0); r["note"] = r.get("note", "") + " · cut to your cash"
            r["risk_amt"] = round(r["qty"] * (E0 - r["stop"]), 0); r["pct_cap"] = round(r["qty"] * E0 / cap * 100, 1) if cap else None
            pr_left -= r["value"]; pr_used += 1; room["pr"] = room.get("pr", 0) - r["value"]
            continue
        if bk == "etf" and AL.get("etf", 0) > 0:          # 6 Dec 2026: no stock slot, at most ETF_MAX ETFs, cash only
            if len(etf_open) + etf_used >= ETF_MAX:
                r["skip"] = f"ETFs already hold {ETF_MAX} places"; continue
            if r["value"] > left:
                q = math.floor(max(0.0, left) / E0)
                if q <= 0 or q < 0.25 * r["qty"]:
                    r["skip"] = "not enough cash"; continue
                r["qty"], r["value"] = q, round(q * E0, 0); r["note"] = r.get("note", "") + " · cut to your cash"
                r["risk_amt"] = round(q * (E0 - r["stop"]), 0)
            left -= r["value"]; etf_used += 1; continue
        if AL.get(bk, 0) <= 0:
            r["outside"] = True; r["note"] = (r.get("note") or "") + " · outside your split (0% in Systems & allocation): your call"
            if r["value"] > cash:
                q = math.floor(cash / E0)
                if q <= 0 or q < 0.25 * r["qty"]:
                    r["skip"] = "not enough cash"; continue
                r["qty"], r["value"] = q, round(q * E0, 0); r["risk_amt"] = round(q * (E0 - r["stop"]), 0)
            continue
        if r["value"] > room.get(bk, 0):
            q = math.floor(max(0.0, room.get(bk, 0)) / E0)
            if q <= 0 or q < 0.25 * r["qty"]:
                r["skip"] = ("system switched off (0%% in Systems & allocation)" if AL.get(bk, 0) <= 0 else "bucket full (%s max %g%% of capital)" % (bk, AL.get(bk, 0))); continue
            r["qty"], r["value"] = q, round(q * E0, 0); r["note"] = r.get("note", "") + " · cut to the bucket's room"
            r["risk_amt"] = round(q * (E0 - r["stop"]), 0); r["pct_cap"] = round(q * E0 / cap * 100, 1) if cap else None
        if (sw_slots if sw else slots) <= 0:
            r["skip"] = ("no free swing slot (max %d)" % SWING_MAX) if sw else ("no free slot (you picked %d positions)" % N); continue
        E = r.get("trigger") or r["price"]
        avail = sw_cash if sw else cash
        if r["value"] > avail:
            q = math.floor(avail / E)
            if q <= 0 or q < 0.25 * r["qty"]:            # don't open a token position
                r["skip"] = ("no idle cash (%d%% of capital kept for ATH breakouts)" % round(SWING_RESERVE * 100)) if sw else "not enough cash"; continue
            r["qty"], r["value"] = q, round(q * E, 0); r["note"] += " · cut to your cash"
            r["risk_amt"] = round(q * (E - r["stop"]), 0); r["pct_cap"] = round(q * E / cap * 100, 1) if cap else None
        if sw:
            if r["value"] > sw_left or sw_used >= sw_slots:
                r["note"] += " · uses idle cash or a slot the swing trades above would need"; r["reserve"] = True
            sw_left -= r["value"]; sw_used += 1; room[bk] = room.get(bk, 0) - r["value"]
            continue
        if r["value"] > left or used >= slots:
            r["note"] += " · uses cash or a slot the trades ranked above would need"
            r["reserve"] = True
        left -= r["value"]; used += 1; room[bk] = room.get(bk, 0) - r["value"]
    # an exit applies to the system the app bought the stock under (holdings bought elsewhere get every exit listed)
    ex = [dict(e, qty=held.get(e["symbol"], 0)) for e in P.get("exits") or [] if held.get(e["symbol"], 0) > 0
          and (e["symbol"] not in J or not J[e["symbol"]].get("system") or J[e["symbol"]]["system"] == e.get("system"))
          # 13 Dec 2026: a Factor rotation sell only ever sells the ETF units the app bought for it - never an index ETF you hold yourself
          and (e.get("system") != "Factor rotation" or (J.get(e["symbol"]) or {}).get("system") == "Factor rotation")]
    have = {x["symbol"] for x in ex}
    ex += [dict(x, qty=held.get(x["symbol"], 0)) for x in adopted_exits(J, held) if x["symbol"] not in have]
    have = {x["symbol"] for x in ex}
    ex += [dict(x, qty=min(held.get(x["symbol"], 0), int(J[x["symbol"]].get("qty") or 0) or held.get(x["symbol"], 0))) for x in flag_exits(J, held) if x["symbol"] not in have]
    have = {x["symbol"] for x in ex}
    ex += [dict(x, qty=min(held.get(x["symbol"], 0), int(J[x["symbol"]].get("qty") or 0) or held.get(x["symbol"], 0))) for x in basket_exits(J, held) if x["symbol"] not in have]
    have = {x["symbol"] for x in ex}
    try:                                                    # 6 Dec 2026: ETF ATH exits for ETFs a system bought
        ex += [dict(x, qty=held.get(x["symbol"], 0)) for x in etf_rows(exits=True)
               if held.get(x["symbol"], 0) > 0 and x["symbol"] not in have and (J.get(x["symbol"]) or {}).get("system") == "ETF ATH"]
        have = {x["symbol"] for x in ex}
    except Exception as ex_:  # noqa: BLE001
        log("etf_exits", error=str(ex_)[:120])
    try:
        ex += [dict(x, qty=held.get(x["symbol"], 0)) for x in outside_exits(J, held) if x["symbol"] not in have]
    except Exception as ex_:  # noqa: BLE001
        log("outside_exits", error=str(ex_)[:120])
    try:                                                    # 15 Dec 2026: swap stalled holdings for signals held back by a full book
        ex += swap_plan(rows, J, held, ltp, sw_open, ath_open, {x["symbol"] for x in ex}, bk_n=bk_n, cash_av={False: max(0.0, left), True: max(0.0, sw_left)})
    except Exception as ex_:  # noqa: BLE001
        log("swap_plan_error", error=str(ex_)[:200])
    try:
        rows += add_rows(J, held, ltp, cap, RK, left, sw_left)
    except Exception as ex:  # noqa: BLE001
        log("add_rows_error", error=str(ex)[:200])
    if G["status"] == "paused":
        for r in rows:
            if not r["skip"]:
                r["skip"] = "paused: losing streak (guard)"
    trades, recent = trades_view(J, acc)
    own = float(acc.get("own_cash", acc["cash"]))           # 5 Dec 2026: same figures as Auto - sold-option premium is owed, not yours
    real = round(own + (acc.get("holdings_value") or 0) + (acc.get("positions_value") or 0), 2)
    brk = dict(cash=round(own, 2), ledger=round(acc["cash"], 2), holdings=round(acc.get("holdings_value") or 0, 2), todays_buys=round(acc.get("positions_value") or 0, 2),
               rms=acc.get("rms"))                       # 11 Nov 2026: the parts of the account value, shown under the total in Live
    return dict(real_value=real, value_parts=brk, equity=equity_log(real, ((acc.get("rms") or {}).get("collateral") or 0)), holdings=[dict(symbol=h["symbol"], qty=h["qty"], ltp=h.get("ltp"), avg=h.get("avg"),
                value=round(h["qty"] * (h.get("ltp") or 0), 2)) for h in acc["holdings"] if h["qty"] > 0], guard=G, asof=P.get("asof"), generated=P.get("generated"), capital=cap, cash=cash, slots=slots, sys_open=sys_open, picks=N, books_n={"Momentum": [len(ath_open) + bk_n, N], "Baskets": bk_n, "Trend 9/21": [len(sw_open), SWING_MAX]}, risk_pct=round(RK * 100, 2), account_value=acct, capital_set=app_cap or None,
                buckets=[dict(key=k, pct=AL[k], used=round(expo.get(k, 0.0)), room=round(max(0.0, room.get(k, 0.0)))) for k in AL],
                swing=dict(risk_pct=round(SR * 100, 2), slots=sw_slots, max=SWING_MAX, open=len(sw_open), idle_cash=round(sw_cash), reserve_pct=SWING_RESERVE * 100),
                mode="LIVE" if is_live() else "DRY RUN", rows=rows, exits=ex, watch=P.get("watch") or [], held=held,
                trades=trades, recent=recent, perf=perf_view(J, acc), protect=dict(on=PROTECT, ath_net_pct=ATH_NET_PCT * 100, trail_gap_pct=TRAIL_GAP * 100),
                trail=last_trail(), idx_gate=IG, index_gate=P.get("index_gate") or {})


class JFix(BaseModel):
    key: str
    exit: float | None = None
    qty: int | None = None
    remove: bool = False


@app.post("/api/journal/fix")
def journal_fix(body: JFix, _=Depends(auth)):
    """22 Nov 2026: correct a booked trade the journal got wrong (real sell price / quantity), or drop it when it was not an app trade.
    Only the app's own journal changes; nothing is sent to Angel."""
    J = journal(); D = J.get("_done") or {}
    if body.key not in D:
        raise HTTPException(404, "no such booked trade")
    if body.remove:
        D.pop(body.key); log("journal_fix", key=body.key, removed=True)
    else:
        if body.exit is not None and body.exit > 0:
            D[body.key]["exit"] = round(float(body.exit), 2)
        if body.qty is not None and body.qty > 0:
            D[body.key]["qty"] = int(body.qty)
        D[body.key]["est"] = False; D[body.key]["fixed"] = ist_now().date().isoformat(); log("journal_fix", key=body.key, exit=body.exit, qty=body.qty)
    J["_done"] = D; save_journal(J)
    return dict(ok=True)


_PLANC = {"t": 0.0, "d": None, "busy": False}
PLAN_FRESH, PLAN_MAX = 20, (0 if ENV.get("MOCK_BROKER") == "1" else 120)   # 16 Dec 2026: answer from a plan up to 2 min old (tests: off)


@app.middleware("http")
async def _plan_cache_bust(request: Request, call_next):
    """any change (POST / PUT / DELETE) makes the next plan read compute fresh"""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        _PLANC["t"] = 0.0
        for e_ in _SWR.values():
            e_["t"] = 0.0
    return await call_next(request)


# 16 Dec 2026 (Amritpal: "my goal is to make the app lightning fast"): the read-only page reads (/api/terminal, /api/live/pnl) answer
# from a copy up to SWR_MAX s old; past SWR_FRESH s the copy is refreshed in the background for the next view. Any change on the server
# (a POST) makes the next read compute fresh. Orders, sells and bots never read these copies. Off on the mock broker (tests).
_SWR = {}
SWR_ON = ENV.get("MOCK_BROKER") != "1"


def swr(key, fn, fresh=15, maxage=120):
    now = time.time(); e = _SWR.get(key)
    if SWR_ON and e and e.get("d") is not None and now - e["t"] < maxage:
        if now - e["t"] > fresh and not e.get("busy"):
            e["busy"] = True

            def _re():
                try:
                    e.update(d=fn(), t=time.time())
                except Exception as ex:  # noqa: BLE001
                    log("swr_error", key=key, error=str(ex)[:160])
                finally:
                    e["busy"] = False
            threading.Thread(target=_re, daemon=True).start()
        return e["d"]
    d = fn(); _SWR[key] = dict(t=time.time(), d=d, busy=False)
    return d


def swr_warm():
    """keeps the page copies warm while the app is open (seen in the last 5 minutes), so a page never waits for Angel"""
    if not SWR_ON or time.time() - _HB.get("plan_seen", 0) > 300:
        return
    if time.time() - _PLANC["t"] > 60 and not _PLANC["busy"]:
        _PLANC["busy"] = True; threading.Thread(target=_plan_refresh, daemon=True).start()
    for k, f in (("terminal", _terminal), ("live_pnl", _live_pnl)):
        e = _SWR.get(k)
        if e and time.time() - e["t"] > 45 and not e.get("busy"):
            swr(k, f, fresh=0, maxage=600)


def _plan_refresh():
    try:
        d = _plan_compute(); _PLANC.update(t=time.time(), d=d)
    except Exception as ex:  # noqa: BLE001
        log("plan_cache_error", error=str(ex)[:160])
    finally:
        _PLANC["busy"] = False


@app.get("/api/plan")
def get_plan(fresh: int = 0, _=Depends(auth)):
    """16 Dec 2026 (Amritpal: "Loading time is still there" - Today took ~10 s, nearly all of it the journal sync): the page gets the last
    plan if it is under 2 minutes old (and under 20 s: no refresh; older: refreshed in the background for the next view). Orders and
    sells never use this - they compute their own. ?fresh=1 or any change on the server computes it now."""
    _HB["plan_seen"] = time.time(); age = time.time() - _PLANC["t"]
    if not fresh and _PLANC["d"] is not None and age < PLAN_MAX:
        if age > PLAN_FRESH and not _PLANC["busy"]:
            _PLANC["busy"] = True; threading.Thread(target=_plan_refresh, daemon=True).start()
        return dict(_PLANC["d"], cache_age=int(age))
    d = _plan_compute(); _PLANC.update(t=time.time(), d=d)
    return dict(d, cache_age=0)


def _plan_compute():
    """26 Nov 2026 (Amritpal: "how to reduce this time"): the page view uses an account read up to 90 s old (the background loop keeps
    it warm for 15 minutes after the app was opened); every ORDER still reads Angel fresh. Step times go to /api/health (plan_ms)."""
    t0 = time.time(); _HB["plan_seen"] = t0
    try:
        acc = account_cached(90); t1 = time.time()
        out = sized(acc)
        _HB["plan_ms"] = dict(total=int((time.time() - t0) * 1000), account=int((t1 - t0) * 1000), at=ist_now().strftime("%H:%M"), **_SZ_T)
        try:                                     # 15 Dec 2026: the app says when SEBI's cash half blocks stock buys (no misleading Send all)
            out["cash_block"] = margin_block("cash_block") if (_MW.get("d") is not None and time.time() - _MW["t"] < 1800) else ""
        except Exception:  # noqa: BLE001
            out["cash_block"] = ""
        return out
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"plan/broker error: {e}")


@app.get("/api/account")
def account(_=Depends(auth)):
    out = {}
    try:
        out["angel"] = broker.account()
    except Exception as e:  # noqa: BLE001
        out["angel"] = dict(error=str(e))
    # 24 Nov 2026: moomoo's account view opens a session per market (seconds each) - cached a minute so pages load fast
    if _MMC.get("acct") and time.time() - _MMC["acct"][0] < 60:
        out["moomoo"] = _MMC["acct"][1]
    else:
        try:
            out["moomoo"] = moomoo.account(); _MMC["acct"] = (time.time(), out["moomoo"])
        except Exception as e:  # noqa: BLE001
            out["moomoo"] = dict(error=str(e))
    return out


_MMC = {}


@app.get("/api/orders")
def orders(_=Depends(auth)):
    try:
        book = broker.orders()
    except Exception as e:  # noqa: BLE001
        book = [dict(error=str(e))]
    return dict(book=book, log=today_log(), mode="LIVE" if is_live() else "DRY RUN")


# ------------------------------------------------------------------ Trading terminal (3 Dec 2026)
# Amritpal: "Critically review whole app ... make the app like a trading terminal" -> Phase 1: top bar, Today (do now / watch),
# one order ticket, positions / orders / GTTs, open risk and an activity feed. One read for the whole India screen; every ORDER
# still goes through /api/order (same checks, fresh Angel read). The ticket action per buy mirrors /api/order exactly, so the
# button says what will really be sent (GTT at the trigger, limit now, after-market, or not sendable and why).
def term_action(r, ltp, t=None):
    """-> (action, limit or None, text). action: gtt | limit | amo | wait_open | stale | blocked"""
    t = t or ist_now(); E = r.get("trigger") or r["price"]
    if not ltp:
        return "blocked", None, "no live price from Angel right now"
    if r.get("stop") and ltp <= r["stop"]:
        return "blocked", None, f"price {ltp:.2f} is at or below the stop {r['stop']:.2f} - the setup is invalid"
    if r.get("kind") == "MY_GTT":
        T0 = float(r["trigger"])
        if ltp <= T0:
            return "gtt", None, f"GTT buy waits on Angel at {T0:.2f} ({(T0 / ltp - 1) * 100:.1f}% above the price)"
        if ltp > T0 * (1 + CHASE):
            return "stale", None, (f"price is {(ltp / T0 - 1) * 100:.1f}% above your trigger {T0:.2f} - a GTT here only fills on a dip. "
                                   "Set a new trigger, or skip it")
        if not market_open(t):
            return "wait_open", None, f"{(ltp / T0 - 1) * 100:.1f}% past your trigger - buys as a limit in market hours"
        return "limit", round(min(ltp * 1.01, T0 * (1 + CHASE)), 2), f"past your trigger by {(ltp / T0 - 1) * 100:.1f}% - limit buy now"
    st, lim, why = live_check(r, ltp)
    if r.get("kind") in STOP_KINDS and st == "wait":
        return "gtt", None, f"GTT buy waits on Angel at {float(r['trigger']):.2f} ({(float(r['trigger']) / ltp - 1) * 100:.1f}% above the price)"
    if st in ("broken", "missed", "ran"):
        return "blocked", None, why
    if market_open(t):
        return "limit", lim or r["price"], why or "limit buy now"
    if r.get("kind") in STOP_KINDS:
        return "wait_open", None, "already past its trigger - buys as a capped limit in market hours"
    if amo_window(t):
        return "amo", r["price"], f"after-market order at {r['price']:.2f} for the open"
    return "wait_open", None, "send between 15:45 and 08:57 IST (after-market) or in market hours"


def _term_sector():
    try:
        return nind_job().st.get("rows") or {}
    except Exception:  # noqa: BLE001
        return {}


TERM_LOG = {"order": "Sent to Angel", "dry": "Dry run", "gtt_buy": "GTT buy placed", "order_error": "Angel rejected", "gtt_cancel": "GTT cancelled",
            "gtt_cancel_error": "GTT cancel failed", "gtt": "Protective GTT placed", "gtt_error": "Protective GTT failed", "gtt_oco": "Stop + target GTT placed",
            "gtt_oco_error": "Stop + target GTT failed", "gtt_trail": "Stop raised", "gtt_trail_error": "Stop raise failed", "gtt_restop": "Stop re-placed",
            "gtt_resized": "Stop resized", "gtt_buy_cancel": "GTT buy cancelled", "gtt_buy_cancel_error": "GTT buy cancel failed",
            "gtt_orphan_cancel": "Old GTT cancelled", "filled": "Filled", "sold": "Sold", "kill": "Kill switch", "basket": "Basket sent",
            "basket_auto": "Auto basket", "basket_auto_error": "Auto basket failed", "auto_buy": "Auto buy", "auto_sell": "Auto sell",
            "auto_adopt": "Adopted into a system", "auto_adopt_error": "Adopt failed", "auto_manual": "Auto switched off"}


def _term_log(d0):
    """today's lines of the order log (IST day), newest last: what the app sent, placed, cancelled or had rejected."""
    p = os.path.join(DATA, "orders.jsonl"); out = []
    try:
        with open(p, "rb") as f:
            f.seek(0, 2); n = f.tell(); f.seek(max(0, n - 600_000)); L = f.read().decode("utf-8", "ignore").splitlines()[1:]
    except FileNotFoundError:
        return out
    ist = timezone(timedelta(hours=5, minutes=30))
    for ln in L:
        try:
            r = json.loads(ln)
        except Exception:  # noqa: BLE001
            continue
        k = r.get("kind")
        if k not in TERM_LOG:
            continue
        try:
            ti = datetime.fromisoformat(str(r["t"]).replace("Z", "+00:00")).astimezone(ist)
        except Exception:  # noqa: BLE001
            continue
        if ti.date().isoformat() != d0:
            continue
        pp = r.get("params") or {}; px = pp.get("price") or pp.get("trigger") or r.get("price") or r.get("trigger")
        txt = " ".join(str(x) for x in (r.get("side"), r.get("qty"), r.get("symbol")) if x)
        if px:
            txt += f" @ {px}"
        if r.get("error"):
            txt += f" · {str(r['error'])[:160]}"
        out.append(dict(t=ti.strftime("%H:%M"), kind=k, symbol=r.get("symbol"), level="bad" if "error" in k else None, text=f"{TERM_LOG[k]} · {txt}".strip(" ·")))
    return out


@app.get("/api/terminal")
def terminal(fresh: int = 0, _=Depends(auth)):
    _HB["plan_seen"] = time.time()
    return _terminal() if fresh else swr("terminal", _terminal, 10, 90)


def _terminal():
    t0 = time.time(); t = ist_now()
    try:
        acc = account_cached(60); S = sized(acc)
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't read your Angel account: {angel_msg(ex)}")
    G = S.get("guard") or {}
    hold = [h for h in acc["holdings"] if h["qty"] > 0]
    day_pnl = sum(h["qty"] * (h["ltp"] - h["close"]) for h in hold if h.get("close") and h.get("ltp"))
    day_pnl += sum(float(p.get("pnl") or 0) for p in acc.get("positions") or [])
    try:
        A = auto_status()
    except Exception:  # noqa: BLE001
        A = {}
    # live prices for every row in one Angel call
    rows = [r for r in S["rows"] if r.get("tier") != "more"]
    syms = sorted({r["symbol"] for r in rows} | {e["symbol"] for e in S["exits"]} | {x["symbol"] for x in S["trades"]})
    # 3 Dec 2026 (first open after a restart timed out on the phone): the Angel reads run side by side, not one after another
    from concurrent.futures import ThreadPoolExecutor

    def _try(f, dflt):
        try:
            return f()
        except Exception as ex_:  # noqa: BLE001
            return dflt(ex_) if callable(dflt) else dflt
    with ThreadPoolExecutor(4) as px_:
        fQ = px_.submit(_try, lambda: broker.quotes(syms[:150]) if syms else {}, {})
        fO = px_.submit(_try, lambda: list(broker.orders()), lambda ex_: [dict(error=angel_msg(ex_))])
        fG = px_.submit(_try, broker.gtt_list, lambda ex_: [dict(error=angel_msg(ex_))])
        fI = px_.submit(_try, broker.index_quotes, {})
        Q, ob, gl, IQ = fQ.result(), fO.result(), fG.result(), fI.result()
    lt = lambda s: (Q.get(s) or {}).get("ltp") or None  # noqa: E731
    buys, blocked, near = [], [], []
    for r in rows:
        E = r.get("trigger") or r["price"]; px = lt(r["symbol"])
        base = dict(id=r["id"], symbol=r["symbol"], system=r.get("system"), kind=r.get("kind"), tier=r.get("tier"), qty=r.get("qty") or 0,
                    trigger=r.get("trigger"), price=r.get("price"), stop=r.get("stop"), value=r.get("value"), risk_amt=r.get("risk_amt"),
                    pct_cap=r.get("pct_cap"), ltp=px, chg=round((px / Q[r["symbol"]]["prev"] - 1) * 100, 2) if px and (Q.get(r["symbol"]) or {}).get("prev") else None,
                    note=r.get("note") or "", surv=r.get("surv"), reserve=r.get("reserve"), outside=r.get("outside"), target=r.get("target"))
        if r.get("skip") or not (r.get("qty") or 0) > 0:
            why = r.get("skip") or "too small for your capital at this risk"
            if why.startswith("watch only") and px and E and px < E:
                near.append(dict(base, gap=round((E / px - 1) * 100, 2), why=why))
            elif not why.startswith(("already held", "order sent")):
                blocked.append(dict(base, why=why))
            continue
        a, lim, txt = term_action(r, px, t)
        if a == "gtt" and px and E:
            base["gap"] = round((E / px - 1) * 100, 2)
        buys.append(dict(base, action=a, limit=lim, action_text=txt, auto=bool(A.get("stock_buy") and not r.get("reserve") and not r.get("outside")
                                                                                   and r.get("kind") != "MY_GTT" and not r.get("surv"))))
    near.sort(key=lambda x: x["gap"])
    J = journal(); sysT = {x["symbol"] for x in S["trades"] if x.get("system")}
    exits = []
    for e in S["exits"]:
        if not e.get("qty"):
            continue
        h = next((h for h in hold if h["symbol"] == e["symbol"]), {})
        exits.append(dict(id=e["id"], symbol=e["symbol"], qty=e["qty"], system=e.get("system"), why=e.get("why") or "", ltp=lt(e["symbol"]) or h.get("ltp"),
                          pnl=round(h["qty"] * (h["ltp"] - h["avg"])) if h.get("avg") and h.get("ltp") else None, outside=bool(e.get("outside")),
                          auto=bool(A.get("stock_sell") and e["symbol"] in sysT and not e.get("outside"))))
    # positions with their protective level and the risk left if every stop hits
    SEC = _term_sector(); pos = []; risk = 0.0; by_sec = {}
    hmap = {h["symbol"]: h for h in hold}
    for x in S["trades"]:
        if x.get("state") != "open":
            continue
        h = hmap.get(x["symbol"]) or {}; q = h.get("qty") or x.get("qty") or 0; px = h.get("ltp") or x.get("ltp") or lt(x["symbol"])
        if not q:
            continue
        lv = x.get("gtt_trigger") or x.get("stop")
        r_ = max(0.0, q * (px - lv)) if px and lv else None
        sec = (SEC.get(x["symbol"]) or ["", "Other"])[1] or "Other"
        if r_:
            risk += r_; by_sec[sec] = by_sec.get(sec, 0.0) + r_
        avg = h.get("avg") or x.get("entry")
        pos.append(dict(symbol=x["symbol"], system=x.get("system"), qty=q, avg=avg, ltp=px, pnl=round(q * (px - avg)) if px and avg else None,
                        day=round(q * (px - h["close"])) if h.get("close") and px else None, stop=lv, gtt=bool(x.get("gtt_id")), gtt_error=x.get("gtt_error"),
                        risk=round(r_) if r_ is not None else None, sector=sec, R=x.get("R")))
    pos.sort(key=lambda p: -(p["qty"] * (p["ltp"] or 0)))
    sysH = {p["symbol"] for p in pos}
    other = [dict(symbol=h["symbol"], qty=h["qty"], avg=h.get("avg"), ltp=h.get("ltp"), pnl=round(h["qty"] * (h["ltp"] - h["avg"])) if h.get("avg") and h.get("ltp") else None)
             for h in hold if h["symbol"] not in sysH and h["symbol"] not in {x["symbol"] for x in S["trades"] if x.get("state") in ("pending", "exiting")}]
    nav = float(G.get("nav") or S.get("real_value") or 0)
    # orders and GTTs on Angel
    # activity: the app's alerts for India today + the order log, newest first
    d0 = t.date().isoformat(); act = []
    try:
        for x in alerts_load().get("items", []):
            if alMk_(x) != "NSE":
                continue
            try:
                ti = datetime.fromisoformat(x["t"].replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=5, minutes=30)))
            except Exception:  # noqa: BLE001
                continue
            if ti.date().isoformat() == d0:
                act.append(dict(t=ti.strftime("%H:%M"), kind=x.get("kind"), level=x.get("level"), symbol=x.get("symbol"), text=x.get("text")))
    except Exception:  # noqa: BLE001
        pass
    for r in _term_log(d0):
        act.append(r)
    act.sort(key=lambda a: a["t"], reverse=True)
    # regime: index trend gate and today's index moves
    ig = S.get("index_gate") or {}
    reg = dict(gate=S.get("idx_gate"), indices={k: dict(ok=v.get("ok"), from_high=v.get("from_high")) for k, v in ig.items()},
               live={k: round((v["ltp"] / v["prev"] - 1) * 100, 2) for k, v in IQ.items() if v.get("ltp") and v.get("prev")},
               gate_blocked=sum(1 for b in blocked if str(b.get("why", "")).startswith(("RSI gate", "index gate"))))
    # 3 Dec 2026 (Amritpal: "this does not show basket list"): India baskets from the Baskets page - Buy now (with whether their GTTs
    # are on Angel) and near their trigger - with today's live move
    bk = []
    try:
        pushed = ((_b5_cfg().get("NSE") or {}).get("A") or {}).get("pushed", {})
        try:
            BL = (basket5_live() or {}).get("rows") or {}
        except Exception:  # noqa: BLE001
            BL = {}
        for r in basket_json().get("rows") or []:
            if r.get("variant") not in B5_AUTO_VARIANTS or r.get("state") not in ("live", "wait"):
                continue
            if r["state"] == "wait" and (r.get("gap") is None or r["gap"] > 5):
                continue
            L = BL.get(r["id"]) or {}
            bk.append(dict(id=r["id"], name=r.get("group") or r.get("name"), system=r.get("system"), state=r["state"], buy_now=bool(r.get("buy_now")),
                           pushed=r["id"] in pushed, trigger=r.get("trigger"), entry=r.get("entry"), gap=r.get("gap"), risk_pct=r.get("risk_pct"),
                           members=(r.get("members") or [])[:5], today_pct=L.get("today_pct"), vs_ref_pct=L.get("vs_ref_pct")))
        bk.sort(key=lambda b: (b["state"] != "live", not b["buy_now"], b.get("gap") or 0))
    except Exception as ex:  # noqa: BLE001
        log("terminal_baskets", error=str(ex)[:160])
    return dict(
        at=t.isoformat(timespec="seconds"), market_open=market_open(t), mode=S["mode"], ms=int((time.time() - t0) * 1000), baskets=bk,
        top=dict(value=round(nav), cash=round(S["cash"]), day_pnl=round(day_pnl), day_pct=round(day_pnl / nav * 100, 2) if nav else None,
                 from_high=G.get("dd_pct"), peak=G.get("peak"), capital=S.get("capital"), auto_on=bool(A.get("any_on")), auto=A.get("on") or [],
                 orders_live=S["mode"] == "LIVE"),
        regime=reg, exits=exits, buys=buys, near=near[:15], blocked=blocked[:30],
        positions=pos, other=other, risk=dict(total=round(risk), pct=round(risk / nav * 100, 2) if nav else None,
                                              by_sector=sorted([dict(sector=k, amt=round(v), pct=round(v / nav * 100, 2) if nav else None) for k, v in by_sec.items()], key=lambda z: -z["amt"]),
                                              largest_pct=round(max((p["qty"] * (p["ltp"] or 0) for p in pos), default=0) / nav * 100, 1) if nav else None),
        orders=ob[:40], gtts=gl[:60], activity=act[:60])


class Order(BaseModel):
    id: str
    qty: int
    confirm: str
    mine: bool = False          # 6 Dec 2026: Your action - a system signal held back only by cash / slot, bought by you from Auto


MINE_OK = re.compile(r"^$|not enough cash|no free (swing )?slot|no idle cash|bucket full|cash reserve|would use cash")


class Cleanup(BaseModel):
    symbols: list[str]
    password: str = ""
    confirm: str = ""


@app.post("/api/cleanup/sell")
def cleanup_sell(body: Cleanup, request: Request, _=Depends(auth)):
    """25 Nov 2026 (Amritpal: square off the holdings no system owns and start clean - "give me that option in app itself"):
    sells the WHOLE holding of each ticked stock that no system manages (journal open / pending / exiting = a system's, left alone).
    Market hours: limit 0.5% under the live price; 15:45-08:57 IST: AMO limit 2% under the last price. Needs the app password and
    typing SELL <n>. Dry run unless Live orders is on. Each sale is logged; the daily order limit applies."""
    ip = request.client.host if request.client else "?"
    n, t0 = FAILS.get(ip, (0, 0))
    if n >= 5 and time.time() - t0 < 900:
        raise HTTPException(429, "too many attempts, wait 15 minutes")
    syms = [x.strip().upper() for x in body.symbols if x.strip()]
    if not syms:
        raise HTTPException(400, "tick at least one stock")
    if body.confirm.strip().upper() != f"SELL {len(syms)}":
        raise HTTPException(400, f'type "SELL {len(syms)}" to confirm')
    if not check_pw(body.password):
        FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    t = ist_now(); mo = market_open(t); amo = amo_window(t) and not mo
    if not mo and not amo:
        raise HTTPException(400, "send in market hours, or between 15:45 and 08:57 IST as an after-market order")
    try:
        acc = account_cached(30)
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't read your Angel account: {angel_msg(ex)}")
    held = {h["symbol"]: h for h in acc["holdings"] if h["qty"] > 0}
    J = journal(); owned = {k for k, e in J.items() if not k.startswith("_") and e.get("state") in ("open", "pending", "exiting")}
    done = today_log(); left = MAX_ORDERS_DAY - len([r for r in done if r.get("kind") == "order"])
    res = []
    for sym in syms:
        h = held.get(sym)
        if not h:
            res.append(dict(symbol=sym, ok=False, msg="not in your holdings")); continue
        if sym in owned:
            res.append(dict(symbol=sym, ok=False, msg="a system manages it - it sells on the system's exit (or Release it first)")); continue
        if left <= 0:
            res.append(dict(symbol=sym, ok=False, msg=f"daily limit of {MAX_ORDERS_DAY} orders reached")); continue
        try:
            px = broker.ltp(sym) if mo else (h.get("ltp") or h.get("close"))
        except Exception:  # noqa: BLE001
            px = h.get("ltp")
        if not px:
            res.append(dict(symbol=sym, ok=False, msg="no price from Angel right now")); continue
        p = broker.params(sym, "SELL", int(h["qty"]), px * (0.995 if mo else 0.98), amo=amo)
        rec = dict(id=f"CLEAN-{sym}-{t.date().isoformat()}", symbol=sym, side="SELL", qty=int(h["qty"]), params=p, ist_date=t.date().isoformat(), cleanup=True)
        if not is_live():
            log("dry", **rec); res.append(dict(symbol=sym, ok=True, sent=False, qty=int(h["qty"]), price=p["price"], msg="dry run")); continue
        try:
            oid = broker.place(p)
        except Exception as ex:  # noqa: BLE001
            log("order_error", error=str(ex)[:200], **rec); res.append(dict(symbol=sym, ok=False, msg=f"Angel rejected it: {angel_msg(ex)}")); continue
        log("order", order_id=oid, **rec); left -= 1
        res.append(dict(symbol=sym, ok=True, sent=True, qty=int(h["qty"]), price=p["price"], order_id=oid, msg="sent" + (" (AMO)" if amo else "")))
    _acc["d"] = None; _OB["d"] = None
    return dict(mode="LIVE" if is_live() else "DRY RUN", results=res)


class InTidyItem(BaseModel):
    symbol: str
    act: str


class InTidy(BaseModel):
    items: list[InTidyItem]
    confirm: str = ""
    password: str = ""


@app.get("/api/in/holdings")
def in_holdings(_=Depends(auth)):
    """13 Dec 2026 (Amritpal: "Replicate same system for everything"): the Angel version of the moomoo holdings screen - every holding
    with what the app does with it: managed (a system's journal entry, a bot's open trade, or a Wealth Creation Pie ETF), adoptable
    (the system its chart fits + the line it exits on) or in no system (yours to sell or keep)."""
    try:
        acc = account_cached(30)
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't read your Angel account: {angel_msg(ex)}")
    J = journal(); bot = bot_held()
    rows = []
    for h in acc["holdings"]:
        if (h.get("qty") or 0) <= 0:
            continue
        sym = h["symbol"]; ltp = h.get("ltp") or h.get("close"); avg = h.get("avg")
        r = dict(symbol=sym, qty=h["qty"], cost=avg, price=ltp,
                 pnl=round((float(ltp) - float(avg)) * float(h["qty"])) if ltp and avg else None)
        e = J.get(sym) or {}
        if e.get("state") in ("open", "pending", "exiting"):
            r.update(managed=e.get("system") or "a system", stop=e.get("gtt_trigger") or e.get("stop"))
        elif sym in bot:
            r.update(managed="a bot")
        elif is_etf(sym):
            r.update(managed="Wealth Creation Pie")
        else:
            try:
                a = adopt_suggest(sym)
                if a.get("suggest"):
                    r.update(adopt=a["suggest"], stop=a.get("stop"), why=a.get("why"))
                else:
                    r.update(why=a.get("why"))
            except Exception as ex:  # noqa: BLE001
                r.update(why=f"couldn't read the chart: {angel_msg(ex)}")
        rows.append(r)
    rows.sort(key=lambda r: (bool(r.get("managed")), not r.get("adopt"), r["symbol"]))
    return dict(mode="LIVE" if is_live() else "DRY RUN", rows=rows)


@app.post("/api/in/tidy")
def in_tidy(body: InTidy, request: Request, _=Depends(auth)):
    """13 Dec 2026 (Amritpal: "Replicate same system for everything"): Angel holdings - Manage (adopt into the suggested system) / Sell
    (the whole holding, same rules as Clean up: limit 0.5% under in market hours, AMO 2% under outside) in one go after DO <n>.
    Sells still need the app password, as Clean up always has."""
    items = [i for i in body.items if i.act in ("adopt", "sell")]
    if not items:
        raise HTTPException(400, "nothing chosen")
    if body.confirm.strip().upper() != f"DO {len(items)}":
        raise HTTPException(400, f"type DO {len(items)} to confirm")
    out = []
    sells = [i.symbol.upper().strip() for i in items if i.act == "sell"]
    for i in items:
        if i.act != "adopt":
            continue
        sym = i.symbol.upper().strip()
        try:
            a = adopt_suggest(sym)
            if not a.get("suggest"):
                raise HTTPException(400, a.get("why") or "no system fits it today")
            r = adopt(Adopt(symbol=sym, system=a["suggest"], confirm=f"ADOPT {sym}"))
            nm = "Momentum" if a["suggest"] == "Monthly ATH" else a["suggest"]
            out.append(dict(symbol=sym, act="adopt", ok=True, msg=r.get("msg") or f"{sym}: {nm} manages it, stop {r.get('protect') or '-'} on Angel"
                            + (f" (stop not placed: {r['gtt_error']})" if r.get("gtt_error") else "")))
        except HTTPException as ex:
            out.append(dict(symbol=sym, act="adopt", ok=False, msg=f"{sym}: {ex.detail}"))
        except Exception as ex:  # noqa: BLE001
            out.append(dict(symbol=sym, act="adopt", ok=False, msg=f"{sym}: {angel_msg(ex)}"))
    if sells:
        try:
            r = cleanup_sell(Cleanup(symbols=sells, password=body.password, confirm=f"SELL {len(sells)}"), request)
            for x in r["results"]:
                out.append(dict(symbol=x["symbol"], act="sell", ok=x["ok"],
                                msg=f"{x['symbol']}: " + (f"sell {x.get('qty')} limit {x.get('price')} {x.get('msg')}" if x["ok"] else x["msg"])))
        except HTTPException as ex:
            out += [dict(symbol=s_, act="sell", ok=False, msg=f"{s_}: {ex.detail}") for s_ in sells]
    log("in_tidy", done=[f"{x['act']} {x['symbol']} {'ok' if x['ok'] else 'refused'}" for x in out])
    return dict(ok=all(x["ok"] for x in out), results=out, mode="LIVE" if is_live() else "DRY RUN")


class TermSell(BaseModel):
    symbol: str
    qty: int
    confirm: str


@app.post("/api/term/sell")
def term_sell(body: TermSell, _=Depends(auth)):
    """3 Dec 2026 terminal: Sell on a position (your call, not the system's exit). Market hours: limit 0.5% under the live price;
    15:45-08:57 IST: after-market limit 2% under the last price. The sell goes first; its protective GTT is cancelled only after
    Angel accepts the sell (so the stop never leaves a position unprotected if the sell is refused). Confirm "SELL <qty> <SYMBOL>"."""
    sym = body.symbol.strip().upper()
    if body.confirm.strip().upper() != f"SELL {body.qty} {sym}":
        raise HTTPException(400, f'confirm must be "SELL {body.qty} {sym}"')
    t = ist_now(); mo = market_open(t); amo = amo_window(t) and not mo
    if not mo and not amo:
        raise HTTPException(400, "send in market hours, or between 15:45 and 08:57 IST as an after-market order")
    try:
        acc = account_cached(20)
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't read your Angel account: {angel_msg(ex)}")
    h = next((h for h in acc["holdings"] if h["symbol"] == sym and h["qty"] > 0), None)
    if not h:
        raise HTTPException(400, "not in your holdings")
    if not 1 <= body.qty <= int(h["qty"]):
        raise HTTPException(400, f"you hold {int(h['qty'])}")
    done = today_log()
    if len([r for r in done if r.get("kind") == "order"]) >= MAX_ORDERS_DAY:
        raise HTTPException(429, f"daily limit of {MAX_ORDERS_DAY} orders reached")
    try:
        px = broker.ltp(sym) if mo else (h.get("ltp") or h.get("close"))
    except Exception:  # noqa: BLE001
        px = h.get("ltp")
    if not px:
        raise HTTPException(400, "no price from Angel right now - try again in a minute")
    p = broker.params(sym, "SELL", body.qty, px * (0.995 if mo else 0.98), amo=amo)
    rec = dict(id=f"TSELL-{sym}-{t.strftime('%Y%m%d%H%M%S')}", symbol=sym, side="SELL", qty=body.qty, params=p, ist_date=t.date().isoformat(), manual=True)
    if not is_live():
        log("dry", **rec)
        return dict(ok=True, mode="DRY RUN", sent=False, order=p, msg="Dry run: this is exactly what would be sent. Nothing went to Angel.")
    try:
        oid = broker.place(p)
    except Exception as ex:  # noqa: BLE001
        log("order_error", error=str(ex)[:200], **rec); _acc["d"] = None
        raise HTTPException(502, f"Angel rejected the sell: {angel_msg(ex)} - your stop on Angel is unchanged")
    log("order", order_id=oid, **rec); _acc["d"] = None; _OB["d"] = None
    J = journal(); e = J.get(sym); msg = f"Sell {body.qty} {sym} sent at {p['price']}" + (" (after-market)" if amo else "")
    if e and not sym.startswith("_"):
        full = body.qty >= int(h["qty"])
        if full and e.get("gtt_id"):
            try:
                broker.gtt_cancel(e["gtt_id"], sym); log("gtt_cancel", symbol=sym, gtt_id=e["gtt_id"]); msg += "; its stop GTT cancelled"
            except Exception as ex:  # noqa: BLE001
                log("gtt_cancel_error", symbol=sym, error=str(ex)[:200]); msg += f"; couldn't cancel its stop GTT ({angel_msg(ex)}) - cancel it in Angel"
            e.update(gtt_id=None)
        elif not full:
            msg += "; the stop GTT still covers the full quantity - it is resized after the fill"
        if full:
            e.update(state="exiting", order_id=str(oid), exit_px=float(p["price"]), exit_why="sold by you")
        J[sym] = e; save_journal(J)
    return dict(ok=True, mode="LIVE", sent=True, order_id=oid, order=p, msg=msg)


@app.post("/api/order")
def order(body: Order, _=Depends(auth)):
    try:
        S = sized()
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't read your Angel account: {angel_msg(ex)}")
    done = today_log()
    if any(r.get("id") == body.id and r.get("kind") == "order" for r in done):
        raise HTTPException(409, "already sent today")
    if len([r for r in done if r.get("kind") == "order"]) >= MAX_ORDERS_DAY:
        raise HTTPException(429, f"daily limit of {MAX_ORDERS_DAY} orders reached")
    row = next((r for r in S["rows"] if r["id"] == body.id), None)
    ex = next((r for r in S["exits"] if r["id"] == body.id), None)
    if not row and not ex:
        raise HTTPException(404, "not in today's plan")
    t = ist_now(); amo = amo_window(t) and not market_open(t)
    if body.mine and not row:
        raise HTTPException(404, "not in today's plan")
    if row:
        # 6 Dec 2026 (Amritpal: "if I want buy fresh one I should have a buy button for app to place auto buy with gtt in angel"):
        # Your action = a system row held back only by cash / a full slot / the reserve. Same order path, sizes and protective stop as the
        # app's own buys; the cash check is Angel's (its RMS refuses a buy the account can't pay for).
        mine = bool(body.mine)
        if mine:
            if row.get("surv") or row.get("outside") or row.get("kind") == "MY_GTT" or not MINE_OK.search(row.get("skip") or ""):
                raise HTTPException(400, f"not a Your-action buy: {row.get('skip') or 'the app buys this one itself'}")
            if row["symbol"] in (S.get("held") or {}) and (S.get("held") or {}).get(row["symbol"]):
                raise HTTPException(400, "already held")
        elif row["skip"]:
            raise HTTPException(400, row["skip"])
        qmax = int(row.get("qty_full") or 0) if mine else row["qty"]
        if body.qty < 1 or body.qty > qmax:
            raise HTTPException(400, f"quantity must be 1..{qmax}")
        E = row.get("trigger") or row["price"]
        if body.qty * E > min(MAX_ORDER_VALUE, MAX_POS_PCT * S["capital"], float("inf") if mine else S["cash"]):
            raise HTTPException(400, "order value above the limits")
        side = "BUY"
        if row["kind"] == "MY_GTT":
            # 19 Nov 2026: a GTT buy whose trigger is already BELOW the price only fills on a dip (MEESHO 252.64 vs 259) - not a
            # breakout buy. Above the trigger: buy now as a capped limit (within CHASE) in market hours, else don't send.
            try:
                ltp = broker.ltp(row["symbol"])
            except Exception:  # noqa: BLE001
                ltp = None
            if not ltp:
                raise HTTPException(400, "no price from Angel right now - try again in a minute")
            if ltp <= row["stop"]:
                raise HTTPException(400, f"not sent: the price {ltp:.2f} is at or below your stop {row['stop']:.2f}")
            T0 = float(row["trigger"])
            if ltp > T0:
                if not market_open(t) or ltp > T0 * (1 + CHASE):
                    raise HTTPException(400, f"not sent: the price {ltp:.2f} is already {(ltp / T0 - 1) * 100:.1f}% above the trigger {T0:.2f}. "
                                             f"A GTT buy here would only fill on a dip. "
                                             + ("In market hours it buys as a limit if still within " + f"{CHASE * 100:.0f}% of the trigger." if ltp <= T0 * (1 + CHASE) else "Skip it or set a new trigger."))
                p = broker.params(row["symbol"], side, body.qty, round(min(ltp * 1.01, T0 * (1 + CHASE)), 2))
            else:
                p = dict(gtt="BUY", symbol=row["symbol"], qty=body.qty, trigger=row["trigger"], limit=row["price"])
        elif row["kind"] in STOP_KINDS and _stop_waits(row):
            # 13 Nov 2026: a buy-stop still below its trigger goes on Angel as a GTT buy (sits there until the price reaches the
            # trigger, any day this month) instead of a day SL order that lapsed every evening. The server cancels it if the
            # setup ends first (gtt_buy_upkeep). Above the trigger -> the branches below (limit now / missed).
            ltp = broker.ltp(row["symbol"])
            if ltp and row.get("stop") and ltp <= row["stop"]:
                raise HTTPException(400, f"not sent: the price {ltp:.2f} is at or below the plan stop {row['stop']:.2f}")
            p = dict(gtt="BUY", symbol=row["symbol"], qty=body.qty, trigger=row["trigger"], limit=row["price"])
        elif market_open(t):
            ltp = broker.ltp(row["symbol"])
            st, lim, why = live_check(row, ltp)
            if st in ("broken", "missed", "ran"):
                raise HTTPException(400, f"not sent: {why}")
            p = broker.params(row["symbol"], side, body.qty, lim or row["price"])   # 9/21, breakouts, or a buy-stop already triggered: LIMIT, capped
        else:
            if row["kind"] in STOP_KINDS:
                raise HTTPException(400, "this buy-stop is already above its trigger - send it in market hours (it buys as a capped limit)")
            if not amo:
                raise HTTPException(400, "send between 15:45 and 08:57 IST (AMO) or during market hours")
            p = broker.params(row["symbol"], side, body.qty, row["price"], amo=True)
        sym = row["symbol"]
    else:
        if body.qty < 1 or body.qty > ex["qty"]:
            raise HTTPException(400, f"you hold {ex['qty']}")
        side, sym = "SELL", ex["symbol"]
        ltp = broker.ltp(sym) if market_open(t) else (ex.get("ref") or 0)
        if not ltp:
            raise HTTPException(400, "no price")
        p = broker.params(sym, side, body.qty, ltp * 0.99, amo=amo)
    if body.confirm.strip().upper() != f"{side} {body.qty} {sym}".upper():
        raise HTTPException(400, f'confirm must be "{side} {body.qty} {sym}"')
    rec = dict(id=body.id, symbol=sym, side=side, qty=body.qty, params=p, ist_date=t.date().isoformat())
    prot = None
    if side == "BUY" and PROTECT:
        lv = protect_level(row["kind"], row.get("stop"))
        if lv:
            prot = dict(trigger=round(lv, 2), limit=round(lv * (1 - GTT_LIMIT_GAP), 2),
                        note="at the plan stop (as backtested)" if row["kind"] in EXACT_STOP else f"safety net {ATH_NET_PCT * 100:.0f}% below the plan stop; the system exit is a weekly close below the 30-week SMA")
    if not is_live():
        log("dry", **rec)
        return dict(ok=True, mode="DRY RUN", sent=False, order=p, protect=prot,
                    msg="Dry run: this is exactly what would be sent. Switch to Live orders in the app to send for real.")
    if side == "SELL":
        J0 = journal(); e0 = J0.get(sym) or {}
        if e0.get("gtt_id"):
            try:
                broker.gtt_cancel(e0["gtt_id"], sym); log("gtt_cancel", symbol=sym, gtt_id=e0["gtt_id"])
            except Exception as ex:  # noqa: BLE001
                log("gtt_cancel_error", symbol=sym, error=str(ex)[:200])
        if e0.get("add"):
            _cancel_add(sym, e0, "sold from the app"); save_journal(J0)
    if p.get("gtt") == "BUY":
        try:
            gid, gp = broker.gtt_buy(sym, body.qty, row["trigger"], row["price"])
        except Exception as e:  # noqa: BLE001
            log("order_error", error=str(e), **rec); _acc["d"] = None; _OB["d"] = None
            if is_surv_err(e):
                surv_mark(sym)
            raise HTTPException(502, f"Angel rejected the GTT for {sym}: {angel_msg(e)}")
        log("gtt_buy", gtt_id=gid, **rec)
        J = journal()
        if row["kind"] == "ADD_STOP":
            J[sym]["add"] = dict(gtt_buy_id=gid, qty=body.qty, trigger=float(row["trigger"]), day=t.date().isoformat(), plan_id=row.get("id"))
            save_journal(J)
            return dict(ok=True, mode="LIVE", sent=True, gtt_id=gid, order=gp, protect=None,
                        msg=f"Add GTT buy placed on Angel at {float(row['trigger']):.2f}: it waits there until the price trades above the level. "
                            "After the fill the stop on Angel is resized to cover all your shares.")
        if row["kind"] == "MY_GTT":
            mp0 = mypicks().get(sym) or {}; R0 = float(row["trigger"]) - float(row.get("stop") or 0)
            J[sym] = dict(since=t.date().isoformat(), system="My pick", kind="MY_GTT", stop=row.get("stop"), entry=float(row["trigger"]),
                          qty=body.qty, order_id=None, gtt_buy_id=gid, state="pending",
                          target=None if str(mp0.get("src", "")).startswith(("Turtle", "Cup")) and not mp0.get("target")
                          else round(float(mp0.get("target") or (float(row["trigger"]) + MY_TARGET_R * R0)), 2))
            msg = "GTT buy placed on Angel (good for a year). When it fills, the protective GTT stop goes in at your stop."
        else:
            J[sym] = dict(since=t.date().isoformat(), system=row.get("system"), kind=row.get("kind"), stop=row.get("stop"), entry=float(row["trigger"]),
                          qty=body.qty, order_id=None, gtt_buy_id=gid, state="pending", gtt_month=t.strftime("%Y-%m"), plan_id=row.get("id"))
            tg = auto_target(J[sym], row)
            if tg:
                J[sym]["target"] = tg
            msg = (f"GTT buy placed on Angel at the trigger {float(row['trigger']):.2f}: it waits there until the price reaches it. "
                   "The server cancels it if the setup ends first (month-end, off the plan, or below the stop). After the fill the protective stop goes on.")
        save_journal(J)
        return dict(ok=True, mode="LIVE", sent=True, gtt_id=gid, order=gp, protect=prot, msg=msg)
    try:
        oid = broker.place(p)
    except Exception as e:  # noqa: BLE001
        log("order_error", error=str(e), **rec)
        _acc["d"] = None; _OB["d"] = None
        if is_surv_err(e):
            surv_mark(sym)
        if side == "SELL":          # 19 Dec 2026 (audit): the stop GTT was cancelled for this sell - put it back now that the sell failed
            try:
                J1 = journal(); e1 = J1.get(sym)
                if e1 and e1.get("state") == "open" and e1.get("gtt_id"):
                    e1.pop("gtt_id", None); e1["gtt_tries"] = 0; _protect(sym, e1); save_journal(J1)
            except Exception as ex2:  # noqa: BLE001
                log("gtt_restore_error", symbol=sym, error=str(ex2)[:160])
        raise HTTPException(502, f"Angel rejected {sym}: {angel_msg(e)}")
    _acc["d"] = None; _OB["d"] = None
    if sym in surv_load():
        surv_mark(sym, False)
    log("order", order_id=oid, **rec)
    J = journal()
    if side == "BUY" and row.get("kind") == "ADD_STOP" and sym in J:
        J[sym]["add"] = dict(order_id=str(oid), qty=body.qty, price=float(p["price"]), day=t.date().isoformat(), plan_id=row.get("id"))
        save_journal(J)
        return dict(ok=True, mode="LIVE", sent=True, order_id=oid, order=p, protect=None)
    if side == "BUY" and row.get("kind") == "GOLD" and (J.get(sym) or {}).get("system") == "Gold" and J[sym].get("state") == "open":
        J[sym]["topup"] = dict(order_id=str(oid), qty=body.qty, price=float(p["price"]), day=t.date().isoformat())   # 26 Nov 2026: added on the fill (sync)
    elif side == "BUY":
        J[sym] = dict(since=t.date().isoformat(), system=row.get("system"), kind=row.get("kind"), stop=row.get("stop"),
                      entry=float(p["price"]), qty=body.qty, order_id=str(oid), state="pending")
        if row.get("kind") in ("PATTERN", "PAT_STOP") and row.get("target"):
            J[sym]["plan_target"] = float(row["target"])
        tg = auto_target(J[sym], row)
        if tg:
            J[sym]["target"] = tg
    else:
        e = J.get(sym) or dict(since=t.date().isoformat(), system=ex.get("system"), qty=body.qty)
        e.update(state="exiting", order_id=str(oid), exit_px=float(p["price"]), gtt_id=None); J[sym] = e
    save_journal(J)
    try:
        sync()
    except Exception:  # noqa: BLE001
        pass
    return dict(ok=True, mode="LIVE", sent=True, order_id=oid, order=p, protect=prot)


CHASE = float(ENV.get("CHASE_PCT", "3")) / 100     # how far past the trigger / plan close a buy may still be sent


def plan_rows(P):
    """every buy the app can size: Momentum top/more, swing systems, and bottom-pattern breakouts (watch-only system: sized
    so you can decide, protective stop at the pattern stop, no tested exit)."""
    pat = [dict(x, id=f"PAT-{x['symbol']}-{x.get('signal_date', '')}", system="Bottom pattern", bucket="pt", kind="PATTERN", side="BUY", order="LIMIT",
                when="next open", price=round(float(x["close"]), 2), ref=float(x["close"]), stop=float(x["stop"]),
                exit_rule="pattern stop only (no tested exit; watch-only system)",
                note=f"{x.get('typ', '')} broke its neckline {float(x.get('neck') or 0):,.2f} on {x.get('signal_date', '')}",
                risk_pct=round((1 - float(x["stop"]) / float(x["close"])) * 100, 1))
           for x in P.get("pattern_watch") or [] if x.get("close") and x.get("stop") and x["stop"] < x["close"]]
    mine = [dict(id=f"MY-{x['symbol']}", symbol=x["symbol"], name=x.get("name", ""), system="My pick", bucket="my", kind="MY_GTT", side="BUY",
                 order="GTT", when="GTT buy, good for 1 year", trigger=float(x["trigger"]), price=round(float(x["trigger"]) * (1 + MY_LIMIT_GAP), 2),
                 ref=float(x["trigger"]), stop=float(x["stop"]), exit_rule="protective GTT stop at your stop after the fill; the exit is your call",
                 note=(x.get("note") or "") + (f" · pushed from {x['src']}" if x.get("src") else ""),
                 risk_pct=round((1 - float(x["stop"]) / float(x["trigger"])) * 100, 1)) for x in mypicks().values()]
    return [dict(x, tier="top") for x in P.get("top") or []] + [dict(x, tier="more") for x in P.get("more") or []] + \
        [dict(x, tier="swing") for x in (P.get("swing") or []) + pat + mine] + [dict(x, tier="etf") for x in etf_rows()]


# 6 Dec 2026 (Amritpal: "where are etf and mutual funds that are coming in our systems? I need all of them in auto" -> "ETFs auto, MFs
# listed"): India ETFs on the monthly ATH rules (data/scan/funds.json, fund-scan job 03:00 IST). One ETF per index: the scan's core
# ETF for that index (e.g. NIFTYBEES for Nifty 50) decides - clones that differ by a tracking error are not bought separately.
# NOT separately tested on ETFs (claude: funds.json ath_note) - bucket "etf" starts at 0% (listed, your call) until you tick it live.
ETF_URL = ENV.get("ETF_URL", PLAN_URL.rsplit("/", 1)[0] + "/funds.json")
ETF_MAX = int(ENV.get("ETF_MAX", "5"))
_ETF = {"t": 0, "d": None}
_AMC = ("icici prudential", "hdfc", "axis", "nippon india", "sbi", "kotak", "mirae asset", "motilal oswal", "uti", "aditya birla sun life",
        "bajaj finserv", "dsp", "zerodha", "groww", "edelweiss", "tata", "invesco", "bandhan", "navi", "hsbc", "lic", "quantum", "360 one",
        "angel one", "etf", "index", "fund", "s&p", "&")


def _etf_json():
    if _ETF["d"] is None or time.time() - _ETF["t"] > 1800:
        try:
            _ETF.update(t=time.time(), d=requests.get(ETF_URL, timeout=30).json())
        except Exception as ex:  # noqa: BLE001
            log("etf_fetch_error", error=str(ex)[:120]); _ETF["t"] = time.time()
    return _ETF["d"] or {}


def _etf_index(name):
    n = " " + str(name or "").lower() + " "
    for a in _AMC:
        n = n.replace(" " + a + " ", " ")
    return " ".join(n.replace("nifty50", "nifty 50").split())


def etf_rows(exits=False, mkt="IN"):
    """ETF buy rows (or exit rows with exits=True) in the trade-plan shape. Core ETF per index decides. mkt IN (Angel) / US / AU (moomoo,
    7 Dec 2026)."""
    F = _etf_json(); rows = [x for x in F.get("rows") or [] if x.get("kind") == "etf" and (x.get("market") or "IN") == mkt and x.get("ath") and not x.get("inverse")]
    by = {}
    for x in rows:
        k = _etf_index(x.get("name")); cur = by.get(k)
        if cur is None or (cur.get("extra") and not x.get("extra")):      # the core list (non-"extra") ETF wins
            by[k] = x
    out = []
    for x in by.values():
        a = x["ath"]; sym = x.get("symbol") or x.get("key"); close = float(x.get("close") or 0); sma = float(a.get("sma30") or 0)
        if exits:
            if a.get("status") == "exit next open":
                out.append(dict(id=f"EX-ETF-{sym}", symbol=sym, system="ETF ATH", side="SELL", order="LIMIT", when="next open", ref=close,
                                why="weekly close below the 30-week average (ETF monthly ATH rules)"))
            continue
        if a.get("status") != "breakout" or not close or not sma or sma >= close:
            continue
        out.append(dict(id=f"ETF-{sym}-{a.get('date', '')}", symbol=sym, name=x.get("name", ""), system="ETF ATH", bucket="etf", kind="ATH_BRK", side="BUY",
                        order="LIMIT", when="next open", price=round(close, 2), ref=close, stop=round(sma, 2),
                        exit_rule="weekly close below the 30-week average (as Momentum)", note=f"monthly close above its all-time high · index: {x.get('name', '')} · not separately tested on ETFs",
                        risk_pct=round((1 - sma / close) * 100, 1)))
    return out


# ------------------------------------------------------------------ your own picks -> Live -> Angel GTT buy (10 Nov 2026)
# Any stock panel in the app can push a stock here with a buy trigger and a stop. Live sizes it (outside the split, swing risk)
# and Send places an Angel GTT BUY (trigger -> limit MY_LIMIT_GAP above), good for a year. When it fills the server places the
# usual protective GTT stop at your stop. Removing the pick cancels a GTT that has not triggered yet.
MY_LIMIT_GAP = float(ENV.get("MY_LIMIT_GAP_PCT", "0.5")) / 100
MY_MAX = 30


def mypicks() -> dict:
    try:
        return json.load(open(os.path.join(DATA, "mypicks.json")))
    except Exception:  # noqa: BLE001
        return {}


def _save_mypicks(d):
    json.dump(d, open(os.path.join(DATA, "mypicks.json"), "w"))


class MyPick(BaseModel):
    symbol: str
    trigger: float
    stop: float
    target: float | None = None
    note: str = ""
    src: str = ""
    name: str = ""


@app.get("/api/mypicks")
def get_mypicks(_=Depends(auth)):
    return dict(rows=list(mypicks().values()))


class Target(BaseModel):
    symbol: str
    target: float = 0          # 0 = remove the target (stop only)
    confirm: str = ""


@app.post("/api/target")
def set_target(body: Target, _=Depends(auth)):
    """Stop + target (OCO) for an open trade outside the tested systems (11 Nov 2026). Momentum / Trend keep stop-only:
    their tests sell on the system's line, and a fixed target cut returns. The old GTT is cancelled and a new one placed."""
    sym = body.symbol.strip().upper(); J = journal(); e = J.get(sym)
    if not e or e.get("state") != "open":
        raise HTTPException(400, f"{sym} is not an open trade in the app")
    if e.get("system") in TRAIL_SYS:
        raise HTTPException(400, f"{sym} is in {e.get('system')}: its tested exit is the system line, so no fixed target")
    if body.confirm.strip().upper() != f"TARGET {sym}":
        raise HTTPException(400, f'confirm must be "TARGET {sym}"')
    trig = protect_level(e.get("kind"), e.get("stop")) or e.get("gtt_trigger")
    if body.target and not body.target > (e.get("entry") or 0) * 1.005:
        raise HTTPException(400, "target must be above your buy price")
    e["target"] = round(body.target, 2) if body.target else None
    if not is_live():
        save_journal(J); return dict(ok=True, mode="DRY RUN", msg=f"Dry run: {sym} would get stop {trig:.2f}" + (f" + target {body.target:.2f}" if body.target else " only"))
    if e.get("gtt_id"):
        try:
            broker.gtt_cancel(e["gtt_id"], sym); log("gtt_cancel", symbol=sym, gtt_id=e["gtt_id"])
        except Exception as ex:  # noqa: BLE001
            raise HTTPException(502, f"couldn't cancel the old GTT on Angel: {angel_msg(ex)}")
        e.pop("gtt_id", None)
    e["gtt_tries"] = 0; _protect(sym, e); save_journal(J)
    return dict(ok=bool(e.get("gtt_id")), mode="LIVE", oco=bool(e.get("oco")), gtt_id=e.get("gtt_id"), error=e.get("oco_error") or e.get("gtt_error"),
                msg=(f"{sym}: stop {trig:.2f} + target {body.target:.2f} on Angel (one GTT, whichever hits first)" if e.get("oco")
                     else f"{sym}: stop {trig:.2f} on Angel" + (f" (target refused: {e.get('oco_error')})" if e.get("oco_error") else "")))


@app.post("/api/mypicks")
def add_mypick(body: MyPick, _=Depends(auth)):
    sym = body.symbol.strip().upper().replace(".NS", "")
    if not sym or not body.trigger > 0 or not 0 < body.stop < body.trigger:
        raise HTTPException(400, "stop must be below the buy trigger")
    if body.stop < body.trigger * 0.6:
        raise HTTPException(400, "stop more than 40% below the trigger - check the numbers")
    d = mypicks()
    if sym not in d and len(d) >= MY_MAX:
        raise HTTPException(400, f"at most {MY_MAX} picks - remove some first")
    if body.target is not None and not body.target > body.trigger:
        raise HTTPException(400, "target must be above the buy trigger")
    d[sym] = dict(symbol=sym, trigger=round(body.trigger, 2), stop=round(body.stop, 2), note=body.note[:120], src=body.src[:40],
                  name=body.name[:60], added=ist_now().date().isoformat(),
                  target=None if body.src.startswith(("Turtle", "Cup")) and not body.target   # 19 Nov 2026: Turtle has no target (trail only); 26 Nov: Cup basket too (targets cut the cup winners in the test)
                  else round(body.target if body.target else body.trigger + MY_TARGET_R * (body.trigger - body.stop), 2))
    _save_mypicks(d); log("mypick_add", **d[sym])
    return dict(ok=True, rows=list(d.values()))


@app.delete("/api/mypicks/{sym}")
def del_mypick(sym: str, _=Depends(auth)):
    sym = sym.upper(); d = mypicks(); J = journal(); e = J.get(sym) or {}
    msg = "removed"
    if e.get("kind") == "MY_GTT" and e.get("state") == "pending" and e.get("gtt_buy_id"):
        if is_live():
            try:
                broker.gtt_cancel(e["gtt_buy_id"], sym); msg = "removed and its GTT buy cancelled on Angel"
            except Exception as ex:  # noqa: BLE001
                raise HTTPException(502, f"couldn't cancel the GTT buy on Angel: {angel_msg(ex)}")
        J.pop(sym); save_journal(J)
    d.pop(sym, None); _save_mypicks(d); log("mypick_del", symbol=sym)
    return dict(ok=True, msg=msg, rows=list(d.values()))


def _stop_waits(row):
    """19 Nov 2026: a plan buy-stop goes on Angel as a GTT only when the live price is still BELOW its trigger. No price -> don't
    guess (a GTT placed blind could sit under the market and buy on a dip, as happened with ASAHIINDIA)."""
    try:
        l = broker.ltp(row["symbol"])
    except Exception:  # noqa: BLE001
        l = None
    if not l:
        raise HTTPException(400, "no price from Angel right now - try again in a minute")
    return live_check(row, l)[0] == "wait"


def live_check(r, ltp):
    """In market hours, what a plan buy may do at this live price (matches the backtest: buy at the trigger / next open).
    -> (state, limit_price or None, text). states: wait (buy-stop below trigger), triggered, ok, missed, ran, broken."""
    if not ltp:
        return "ok", None, ""
    if r.get("stop") and ltp <= r["stop"]:
        return "broken", None, f"below the plan stop ({r['stop']:.2f}) - the setup is invalid; can't send"
    if r["kind"] in STOP_KINDS:
        T = r["trigger"]
        if ltp < T:
            return "wait", None, f"{(T / ltp - 1) * 100:.1f}% below the trigger - the buy-stop waits on Angel"
        if ltp <= T * (1 + CHASE):
            return "triggered", round(min(ltp * 1.01, T * (1 + CHASE)), 2), f"triggered (+{(ltp / T - 1) * 100:.1f}% over the trigger) - buy now as a limit"
        return "missed", None, f"{(ltp / T - 1) * 100:.1f}% above the trigger - ran too far past the tested entry; skip"
    ref = r.get("ref") or r["price"]
    if ltp > ref * (1 + CHASE):
        return "ran", None, f"{(ltp / ref - 1) * 100:.1f}% above the plan close - more than {CHASE * 100:.0f}%; wait or skip"
    return "ok", round(min(ltp * 1.01, ref * (1 + CHASE)), 2), ""


# ------------------------------------------------------------------ live prices for the US / ASX shortlists (10 Nov 2026)
# Yahoo's public chart endpoint (no key; Nasdaq-listed US prices real time, others ~15 min delayed), only for the stocks the
# plan shortlists (picks, near-trigger, sells), cached ~45 s. Uses requests (already installed), no new package.
MKT_PLAN = {"US": "us/trade_plan.json", "ASX": "asx/trade_plan.json"}
MKT_TZ = {"US": ("America/New_York", (9, 30), (16, 0)), "ASX": ("Australia/Sydney", (10, 0), (16, 0))}
_mplan, _mq = {}, {}


def mkt_plan(mk):
    c = _mplan.get(mk)
    if c and time.time() - c[0] < 300:
        return c[1]
    if ENV.get("PLAN_FILE"):
        d = json.load(open(os.path.join(os.path.dirname(ENV["PLAN_FILE"]), MKT_PLAN[mk])))
    else:
        r = requests.get(PLAN_URL.rsplit("/", 1)[0] + "/" + MKT_PLAN[mk], timeout=30); r.raise_for_status(); d = r.json()
    _mplan[mk] = (time.time(), d)
    return d


def mkt_open(mk, t=None):
    from zoneinfo import ZoneInfo
    tz, a, b = MKT_TZ[mk]; t = (t or datetime.now(timezone.utc)).astimezone(ZoneInfo(tz))
    return t.weekday() < 5 and a <= (t.hour, t.minute) < b


def yq(sym, mk):
    y = sym if mk == "RAW" else sym.replace(".", "-") + (".AX" if mk == "ASX" else "")
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{y}", params=dict(interval="1d", range="1d"),
                     headers={"User-Agent": "Mozilla/5.0 (Trend Desk personal app)"}, timeout=10)
    r.raise_for_status(); res = r.json()["chart"]["result"][0]; m = res["meta"]
    op = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("open") or [None]
    return dict(ltp=m.get("regularMarketPrice"), prev=m.get("chartPreviousClose") or m.get("previousClose"), high=m.get("regularMarketDayHigh"),
                low=m.get("regularMarketDayLow"), open=op[-1] if op else None, t=m.get("regularMarketTime"))


INDICES = [("Nifty 50", "^NSEI", "IN"), ("Bank Nifty", "^NSEBANK", "IN"), ("Sensex", "^BSESN", "IN"), ("S&P 500", "^GSPC", "US"),
           ("Nasdaq 100", "^NDX", "US"), ("Dow", "^DJI", "US"), ("ASX 200", "^AXJO", "AU"), ("Nikkei", "^N225", "W"),
           ("Gold", "GC=F", "W"), ("Brent", "BZ=F", "W"), ("USD/INR", "INR=X", "W")]


@app.get("/api/indices")
def indices(_=Depends(auth)):
    """live index levels for the Markets tab (Yahoo chart endpoint, cached ~30 s)."""
    c = _mq.get("_idx")
    if c and time.time() - c[0] < 30:
        return c[1]
    from concurrent.futures import ThreadPoolExecutor
    out, errs = {}, []
    def one(it):
        name, y, grp = it
        try:
            q = yq(y, "RAW")
            if q.get("ltp"):
                out[name] = dict(q, grp=grp, src="yahoo")
        except Exception as ex:  # noqa: BLE001
            errs.append(f"{name}: {str(ex)[:80]}")
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(one, INDICES))
    try:                                   # India from Angel when Yahoo didn't answer (Yahoo can refuse cloud servers)
        for n, q in broker.index_quotes().items():
            if n not in out:
                out[n] = dict(q, grp="IN", src="angel")
    except Exception as ex:  # noqa: BLE001
        errs.append(f"Angel indices: {str(ex)[:80]}")
    if errs:
        log("indices_errors", n=len(errs), first=errs[0])
    res = dict(rows=[dict(name=n, **out[n]) for n, _, _ in INDICES if n in out], at=int(time.time()), errors=errs[:3])
    _mq["_idx"] = (time.time(), res)
    return res


@app.get("/api/quotes_mkt")
def quotes_mkt(mk: str = "US", _=Depends(auth)):
    if mk not in MKT_PLAN:
        raise HTTPException(404, "market must be US or ASX")
    c = _mq.get(mk)
    if c and time.time() - c[0] < 45:
        return c[1]
    P = mkt_plan(mk)
    syms = sorted({r["symbol"] for k in ("top", "more", "swing", "watch", "exits", "pattern_watch") for r in P.get(k) or [] if r.get("symbol")})[:60]
    from concurrent.futures import ThreadPoolExecutor
    out = {}
    def one(sym):
        try:
            q = yq(sym, mk)
            if q.get("ltp"):
                out[sym] = q
        except Exception:  # noqa: BLE001
            pass
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(one, syms))
    res = dict(mk=mk, market_open=mkt_open(mk), symbols=out, source="Yahoo Finance (Nasdaq real time, others ~15 min delayed)")
    _mq[mk] = (time.time(), res)
    return res


class MLive(BaseModel):
    symbols: list[str] = []


_ML = {"t": 0.0, "q": {}, "idx": {}, "it": 0.0}


@app.post("/api/markets/live")
def markets_live(body: MLive, _=Depends(auth)):
    """3 Dec 2026 (Amritpal: "when market opens ... sectors trading in green red in order of change"): live last price and previous
    close for up to 1,500 NSE stocks the app groups into sectors / industries / themes, plus the Nifty sector indices. Kept 60 s."""
    syms = sorted({re.sub(r"[^A-Z0-9&-]", "", s.upper()) for s in body.symbols if s})[:1500]
    now = time.time(); t = ist_now()
    stale = [s for s in syms if s not in _ML["q"] or now - _ML["t"] > 60]
    # 16 Dec 2026 (Amritpal: "Loading time is still there" - this read took ~6.5 s): when every asked symbol has a price under 10 minutes
    # old, answer now and refresh the whole set in the background for the next view
    if stale and _ML["q"] and now - _ML["t"] < 600 and all(s in _ML["q"] for s in syms):
        if not _ML.get("busy"):
            _ML["busy"] = True

            def _bg(ss=list(syms)):
                try:
                    Q = broker.quotes(ss); _ML["q"].update({k: (v["ltp"], v["prev"]) for k, v in Q.items() if v.get("ltp")}); _ML["t"] = time.time()
                    _ML["idx"] = broker.index_board(); _ML["it"] = time.time()
                except Exception as ex:  # noqa: BLE001
                    log("mlive_bg_error", error=str(ex)[:160])
                finally:
                    _ML["busy"] = False
            threading.Thread(target=_bg, daemon=True).start()
        stale = []
    if stale:
        try:
            Q = broker.quotes(stale if now - _ML["t"] <= 60 else syms)
        except Exception as ex:  # noqa: BLE001
            raise HTTPException(502, f"couldn't read prices from Angel: {angel_msg(ex)}")
        if now - _ML["t"] > 60:
            _ML["q"] = {}; _ML["t"] = now
        _ML["q"].update({k: (v["ltp"], v["prev"]) for k, v in Q.items() if v.get("ltp")})
    if now - _ML["it"] > 60:
        try:
            _ML["idx"] = broker.index_board(); _ML["it"] = now
        except Exception:  # noqa: BLE001
            pass
    return dict(at=t.isoformat(timespec="seconds"), market_open=market_open(t), q={s: _ML["q"][s] for s in syms if s in _ML["q"]}, idx=_ML["idx"],
                age=int(time.time() - _ML["t"]) if _ML["t"] else None)


@app.get("/api/quotes")
def quotes(_=Depends(auth)):
    """Live prices for today's plan rows, exits and app trades, plus the limit price a buy sent now would get."""
    P = plan(); t = ist_now()
    rows = plan_rows(P); syms = sorted({r["symbol"] for r in rows} | {e["symbol"] for e in P.get("exits") or []}
                                             | {k for k in journal() if not k.startswith("_")})
    try:
        Q = broker.quotes(syms)
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"quotes: {ex}")
    out = {}
    for r in rows:
        q = Q.get(r["symbol"])
        if not q or not q["ltp"]:
            continue
        st, lim, note = live_check(r, q["ltp"]) if market_open(t) else ("ok", None, "")
        out[r["id"]] = dict(symbol=r["symbol"], ltp=q["ltp"], chg_pct=round((q["ltp"] / q["prev"] - 1) * 100, 2) if q["prev"] else None,
                            vs_plan_pct=round((q["ltp"] / r["ref"] - 1) * 100, 2) if r.get("ref") else None,
                            state=st, limit_now=lim, note=note, sendable=st in ("ok", "triggered", "wait"))
    return dict(market_open=market_open(t), ist=t.isoformat(timespec="seconds"), rows=out,
                symbols={s: Q[s] for s in syms if s in Q})


class BasketItem(BaseModel):
    id: str
    qty: int


class Basket(BaseModel):
    items: list[BasketItem]
    confirm: str


class SipItem(BaseModel):
    symbol: str
    qty: int


class Sip(BaseModel):
    items: list[SipItem]
    confirm: str


SIP_ETFS = ("NIFTYBEES", "MID150BEES", "GOLDBEES", "MON100", "LIQUIDBEES")
SIP_MAX = float(ENV.get("SIP_MAX", "200000"))        # most one SIP send may spend


@app.post("/api/sip")
def sip(body: Sip, _=Depends(auth)):
    """The Wealth Creation Pie's monthly ETF buys, with ONE typed confirmation ("SIP <n>"). Only the Pie's ETFs, whole units,
    total within SIP_MAX and your cash, each ETF once a day. Kept out of the systems' journal (no stops, no trailing)."""
    items = [i for i in body.items if i.qty > 0]
    if not items:
        raise HTTPException(400, "nothing to buy")
    bad = [i.symbol for i in items if i.symbol not in SIP_ETFS]
    if bad:
        raise HTTPException(400, f"not a Pie ETF: {', '.join(bad)}")
    if len({i.symbol for i in items}) != len(items):
        raise HTTPException(400, "each ETF once")
    if body.confirm.strip().upper() != f"SIP {len(items)}":
        raise HTTPException(400, f'confirm must be "SIP {len(items)}"')
    done = {r.get("symbol") for r in today_log() if r.get("kind") == "sip"}       # real buys only; dry runs can repeat
    again = [i.symbol for i in items if i.symbol in done]
    if again:
        raise HTTPException(409, f"already sent today: {', '.join(again)}")
    t = ist_now(); open_now = market_open(t); amo = amo_window(t) and not open_now
    if not open_now and not amo:
        raise HTTPException(400, "send during market hours or between 15:45 and 08:57 IST (AMO)")
    try:
        Q = broker.quotes([i.symbol for i in items]); acc = account_cached()
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't read prices or your account: {angel_msg(ex)}")
    out, total = [], 0.0
    for i in items:
        q = Q.get(i.symbol) or {}; px = q.get("ltp") or q.get("prev")
        if not px:
            raise HTTPException(400, f"no price for {i.symbol}")
        lim = px * 1.003                                  # marketable limit, a hair above the last price
        total += i.qty * lim
        out.append(dict(symbol=i.symbol, qty=i.qty, params=broker.params(i.symbol, "BUY", i.qty, lim, amo=amo)))
    if total > min(SIP_MAX, acc["cash"]):
        raise HTTPException(400, f"SIP total ₹{total:,.0f} is above your cash or the SIP limit (₹{SIP_MAX:,.0f})")
    if not is_live():
        for o in out:
            log("sip_dry", symbol=o["symbol"], qty=o["qty"], params=o["params"])
        return dict(ok=True, mode="DRY RUN", sent=False, total=round(total), orders=out,
                    msg="Dry run: these are exactly the orders that would go to Angel. Switch to Live orders to send for real.")
    res = []
    for o in out:
        try:
            oid = broker.place(o["params"]); log("sip", order_id=oid, symbol=o["symbol"], qty=o["qty"], params=o["params"], ist_date=t.date().isoformat())
            res.append(dict(symbol=o["symbol"], qty=o["qty"], ok=True, order_id=oid))
        except Exception as e:  # noqa: BLE001
            log("sip_error", symbol=o["symbol"], qty=o["qty"], error=str(e)[:200])
            res.append(dict(symbol=o["symbol"], qty=o["qty"], ok=False, error=angel_msg(e)))
    _acc["d"] = None; _OB["d"] = None
    return dict(ok=any(r["ok"] for r in res), mode="LIVE", sent=True, total=round(total), results=res)


@app.post("/api/basket")
def basket(body: Basket, _=Depends(auth)):
    """Several plan buys - or system exits (sells) - with ONE typed confirmation ("BASKET <n>"). Each item still goes through every check in /api/order
    (in today's plan, qty <= plan, value/cash limits, once a day, daily order cap); one failing item doesn't stop the rest."""
    items = [i for i in body.items if i.qty > 0]
    if not items:
        raise HTTPException(400, "basket is empty")
    if len({i.id for i in items}) != len(items):
        raise HTTPException(400, "same trade twice in the basket")
    if body.confirm.strip().upper() != f"BASKET {len(items)}":
        raise HTTPException(400, f'confirm must be "BASKET {len(items)}"')
    try:
        S = sized()
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't read your Angel account: {angel_msg(ex)}")
    rows = {r["id"]: r for r in S["rows"]}
    exs = {e["id"]: e for e in S.get("exits") or []}       # 23 Nov 2026 (Amritpal: "sells should also be one click"): exits too
    out = []
    for i in items:
        r = rows.get(i.id) or exs.get(i.id); side = "SELL" if i.id in exs and i.id not in rows else "BUY"
        if not r:
            out.append(dict(id=i.id, ok=False, error="not in today's plan")); continue
        try:
            res = order(Order(id=i.id, qty=i.qty, confirm=f"{side} {i.qty} {r['symbol']}"), True)
            out.append(dict(id=i.id, symbol=r["symbol"], qty=i.qty, ok=True, sent=res.get("sent"), order_id=res.get("order_id"),
                            order=res.get("order"), protect=res.get("protect")))
        except HTTPException as ex:
            out.append(dict(id=i.id, symbol=r["symbol"], qty=i.qty, ok=False, error=ex.detail))
        except Exception as ex:  # noqa: BLE001  (never let one item kill the basket)
            out.append(dict(id=i.id, symbol=r["symbol"], qty=i.qty, ok=False, error=angel_msg(ex)))
        time.sleep(0.4)
    log("basket", n=len(items), ok=sum(o["ok"] for o in out))
    return dict(mode="LIVE" if is_live() else "DRY RUN", results=out)


# ------------------------------------------------------------------ Top Bottom bot (tools/angel/run_bot.py, TB_CHANNEL=app)
TB_DIR = ENV.get("TB_STATE_DIR") or os.path.join(DATA, "tb")
TB_APP = os.path.join(TB_DIR, "app")
TB_DIRS = {"bn": TB_DIR, "nifty": ENV.get("TB_NIFTY_DIR") or os.path.join(DATA, "tb_nifty")}   # Bank Nifty (buy+sell), Nifty (buy only)
# 24 Nov 2026 (Amritpal: automate the Top Bottom basket): buy-only stock-future sleeves, best in the instrument screen and in the
# basket test (claude/top-bottom-basket-smooth-curve.md). Installed by deploy/tb_stocks_setup.sh, each in Dry run until switched.
TB_STOCKS = {"bel": "BEL", "lt": "LT", "tmpv": "TMPV", "tcs": "TCS"}
# 26 Nov 2026: MCX mini commodity sleeves (claude/top-bottom-mcx-minis-test.md), deploy/tb_mcx_setup.sh, Dry run until switched
TB_MCX = {"crude": "CRUDEOILM", "silver": "SILVERMIC", "natgas": "NATGASMINI", "gold": "GOLDPETAL"}
# 5 Dec 2026 (Amritpal: Top Bottom at 0.25% risk, "keep only those bits that I can trade live"): CASH bots - signals from the futures,
# orders in BANKBEES / the shares (delivery, buy only), Rs 5,000 risk a trade (0.25% of Rs 20 L). deploy/tb_cash_setup.sh, Dry run first.
TB_CASH = {"bnc": ("BANKNIFTY", "BANKBEES"), "belc": ("BEL", "BEL"), "ltc": ("LT", "LT")}
# 5 Dec 2026 (Amritpal: "if your backtest results are good on certain banks do it paper and live both"): PROXY bots - the Bank Nifty
# Top Bottom signal traded in one lot of SBI / Axis Bank futures (claude/top-bottom-bn-options-vs-futures-test.md: SBI +Rs 1.07 L/yr,
# Axis +Rs 0.82 L/yr since 2016). Both sides, one at a time (shared lock), only inside fo_room. deploy/tb_proxy_setup.sh, Dry run first.
TB_PROXY = {"bns": ("BANKNIFTY", "SBIN"), "bna": ("BANKNIFTY", "AXISBANK")}
FO_ROOM_FILE = os.path.join(DATA, "fo_room.json")
for _k in list(TB_STOCKS) + list(TB_MCX) + list(TB_CASH) + list(TB_PROXY):
    TB_DIRS[_k] = os.path.join(DATA, "tb_" + _k)


def _tbdir(inst):
    if inst not in TB_DIRS:
        raise HTTPException(404, "unknown Top Bottom instrument")
    return TB_DIRS[inst]


def _tbr(name, default, inst="bn"):
    try:
        return json.load(open(os.path.join(_tbdir(inst), "app", name)))
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        return default


def _tbw(name, obj, inst="bn"):
    d = os.path.join(_tbdir(inst), "app"); os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, name + ".tmp"); json.dump(obj, open(tmp, "w")); os.replace(tmp, os.path.join(d, name))


def tb_live(inst="bn"):
    try:
        return bool(json.load(open(os.path.join(_tbdir(inst), "mode.json"))).get("live"))
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        return False


@app.get("/api/tb")
def tb_state(inst: str = "bn", _=Depends(auth)):
    d = _tbdir(inst); msgs = []
    try:
        with open(os.path.join(d, "app", "messages.jsonl"), encoding="utf-8") as f:
            msgs = [json.loads(x) for x in f.readlines()[-25:]]
    except Exception:  # noqa: BLE001
        pass
    P = _tbr("pending.json", {}, inst); A = _tbr("answers.json", {}, inst)
    # 22 Nov 2026 (Amritpal: live performance on all systems incl. Top Bottom): the bot's own LIVE trade list (state.json; the dry-run
    # book is state_dry.json and is not counted). Fills only - nothing here places or changes an order.
    live_trades = []
    try:
        stj = json.load(open(os.path.join(d, "state.json")))
        live_trades = [dict(entry_date=t.get("EntryDate"), side=t.get("Side"), fill=t.get("Fill"), qty=t.get("Qty"), contract=t.get("Contract"),
                            exit_date=t.get("ExitDate"), exit_fill=t.get("ExitFill"), reason=t.get("Reason"), pnl=t.get("PnL_fill")) for t in (stj.get("trades") or [])[-60:] if t.get("Fill")]
    except Exception:  # noqa: BLE001
        pass
    try:
        lots_cfg = int(json.load(open(os.path.join(d, "config.json"))).get("lots") or 1)
    except Exception:  # noqa: BLE001
        lots_cfg = None
    return dict(inst=inst, retired=inst in TB_RETIRED, cash=TB_CASH.get(inst, (None, None))[1], proxy=TB_PROXY.get(inst, (None, None))[1], installed=os.path.isdir(d), mode="LIVE" if tb_live(inst) else "DRY RUN", auto=tb_auto(inst), lots_cfg=lots_cfg, status=_tbr("status.json", {}, inst),
                pending=[dict(key=k, **v) for k, v in P.items()], answers=A, messages=msgs[::-1], live_trades=live_trades)


@app.get("/api/tb/diag")
def tb_diag(inst: str = "bn", _=Depends(auth)):
    """18 Nov 2026: what systemd says about the Top Bottom bot (written every minute by the watchdog).
    27 Nov 2026: per bot - tb_diag_<inst>.txt (every card had shown the Bank Nifty bot's log)."""
    _tbdir(inst)
    try:
        t = open(os.path.join(DATA, "tb_diag.txt" if inst == "bn" else f"tb_diag_{inst}.txt")).read()[-6000:]
        # 19 Nov 2026: Angel's library prints request headers on errors - hide the API key, session token and IPs
        t = re.sub(r"('Authorization': 'Bearer )[^']+", r"\1[hidden]", t)
        t = re.sub(r"('X-PrivateKey': ')[^']+", r"\1[hidden]", t)
        t = re.sub(r"('X-Client(?:Public|Local)IP': ')[^']+", r"\1[hidden]", t)
        t = re.sub(r"('X-MACAddress': ')[^']+", r"\1[hidden]", t)
        return dict(text=t[-4000:])
    except Exception:  # noqa: BLE001
        return dict(text="no diagnostics yet (the watchdog writes them every minute after the next update)")


class TBAnswer(BaseModel):
    key: str
    value: bool | str
    confirm: str = ""


@app.post("/api/tb/answer")
def tb_answer(body: TBAnswer, inst: str = "bn", _=Depends(auth)):
    P = _tbr("pending.json", {}, inst)
    if body.key not in P:
        raise HTTPException(404, "that approval is no longer pending")
    if body.value is True and tb_live(inst) and body.confirm.strip().upper() != "YES":
        raise HTTPException(400, 'type YES to approve a live trade')
    A = _tbr("answers.json", {}, inst); A[body.key] = body.value; _tbw("answers.json", A, inst)
    if not P[body.key].get("options"):
        P.pop(body.key); _tbw("pending.json", P, inst)
    log("tb_answer", inst=inst, key=body.key, value=body.value)
    return dict(ok=True)


class TBCmd(BaseModel):
    cmd: str


@app.post("/api/tb/cmd")
def tb_cmd(body: TBCmd, inst: str = "bn", _=Depends(auth)):
    if body.cmd not in ("/status", "/stop", "/flat"):
        raise HTTPException(400, "unknown command")
    C = _tbr("commands.json", [], inst); C.append(body.cmd); _tbw("commands.json", C, inst)
    log("tb_cmd", inst=inst, cmd=body.cmd)
    return dict(ok=True, note="the bot picks this up within a few seconds while it runs (09:00-15:30 IST)")


@app.post("/api/tb/mode")
def tb_mode(body: Mode, request: Request, inst: str = "bn", _=Depends(auth)):
    """same safety as the equity switch: live needs the app password + LIVE; dry run is one tap. Applies from the bot's next start."""
    d = _tbdir(inst)
    if body.live:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "LIVE":
            raise HTTPException(400, "type LIVE to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    os.makedirs(d, exist_ok=True)
    json.dump(dict(live=bool(body.live), at=time.time()), open(os.path.join(d, "mode.json"), "w"))
    log("tb_mode", inst=inst, live=body.live)
    return dict(ok=True, mode="LIVE" if body.live else "DRY RUN")


class TBLots(BaseModel):
    lots: int
    password: str = ""


@app.post("/api/tb/lots")
def tb_lots(body: TBLots, request: Request, inst: str = "crude", _=Depends(auth)):
    """26 Nov 2026 (Amritpal: "build one basket for mini or micro futures"): lots per MCX bot, set from the MCX basket's capital.
    Raising needs the app password; lowering is one tap. Applies from the bot's next start while it is flat (an open position keeps
    its lots)."""
    if inst not in TB_MCX:
        raise HTTPException(400, "lots can be set here for the MCX bots only")
    d = _tbdir(inst); p = os.path.join(d, "config.json")
    try:
        cfg = json.load(open(p))
    except Exception:  # noqa: BLE001
        raise HTTPException(404, "bot not installed")
    n = int(body.lots)
    if not 1 <= n <= 100:
        raise HTTPException(400, "lots must be 1-100")
    if n > int(cfg.get("lots") or 1):
        ip = request.client.host if request.client else "?"
        k, t0 = FAILS.get(ip, (0, 0))
        if k >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if not check_pw(body.password):
            FAILS[ip] = (k + 1, time.time()); raise HTTPException(401, "wrong password")
    cfg.update(lots=n, max_lots=n)
    tmp = p + ".tmp"; json.dump(cfg, open(tmp, "w"), indent=2); os.replace(tmp, p)
    log("tb_lots", inst=inst, lots=n)
    return dict(ok=True, inst=inst, lots=n)


class TBAuto(BaseModel):
    on: bool
    password: str = ""
    confirm: str = ""


def tb_auto(inst="bn"):
    try:
        return bool(json.load(open(os.path.join(_tbdir(inst), "auto.json"))).get("on"))
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        return False


@app.post("/api/tb/auto")
def tb_auto_set(body: TBAuto, request: Request, inst: str = "bn", _=Depends(auth)):
    """11 Nov 2026: auto-approve Top Bottom's entry / reversal levels (no tap needed). Turning it ON needs the app password +
    typing AUTO; OFF is one tap. The bot's own limits stay: lots, max lots, daily loss cap, entries a day, its stops.
    Orders reach Angel only when the bot is also in Live mode."""
    d = _tbdir(inst)
    if body.on:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "AUTO":
            raise HTTPException(400, "type AUTO to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    os.makedirs(d, exist_ok=True)
    json.dump(dict(on=bool(body.on), at=time.time()), open(os.path.join(d, "auto.json"), "w"))
    log("tb_auto", inst=inst, on=body.on)
    return dict(ok=True, auto=bool(body.on))


TB_NAME = {"bns": "BN signal → SBI fut", "bna": "BN signal → Axis fut", "bnc": "BANKBEES (cash)", "belc": "BEL (cash)", "ltc": "L&T (cash)", "bn": "Bank Nifty", "nifty": "Nifty", "bel": "BEL", "lt": "L&T", "tmpv": "Tata Motors PV", "tcs": "TCS", "crude": "Crude mini", "silver": "Silver micro", "natgas": "Nat gas mini", "gold": "Gold petal"}


def _tb_cash_short(inst) -> str:
    """5 Dec 2026: a cash bot's share buy (delivery) is paid in cash - pledged stock can't pay for it. '' when your own cash covers
    the buy at its worst-stop size (risk / max stop, capped by cash_max_rs), else the reason."""
    try:
        cfg = json.load(open(os.path.join(TB_DIRS[inst], "config.json")))
        need = float(cfg.get("risk_rs") or 5000) / (float(cfg.get("max_sl_pct") or 2) / 100)
        if cfg.get("cash_max_rs"):
            need = min(need, float(cfg["cash_max_rs"]))
        acc = account_cached(300); cash = min(float(acc.get("cash") or 0), float(acc.get("own_cash", acc.get("cash")) or 0))
        if cash < need:
            return f"the share buy needs about Rs {need:,.0f} of your own cash (pledged stock can't pay for shares); you have Rs {max(cash, 0):,.0f}"
    except Exception as ex:  # noqa: BLE001
        log("tb_cash_short_error", inst=inst, error=str(ex)[:120])
    return ""


def tb_watch():
    """Every pass of the loop: each new Top Bottom approval request -> a phone alert (push) once; with auto-approve on,
    entry / reversal levels (keys BUY:… / SELL:…, yes-no questions) are answered YES at once and you are told."""
    for inst, d in TB_DIRS.items():
        if not os.path.isdir(d):
            continue
        P = _tbr("pending.json", {}, inst)
        if not P:
            continue
        auto = tb_auto(inst); live = tb_live(inst); A = None
        for k, v in P.items():
            txt = str(v.get("text") or k).replace("\n", " ")[:160]
            entry = (k.startswith("BUY:") or k.startswith("SELL:")) and not v.get("options")
            if auto and entry:
                blk = margin_block("cash_block") if inst in TB_CASH else margin_block()
                if not blk and inst in TB_CASH and k.startswith("BUY:") and not _tb_holds(inst):
                    blk = _tb_cash_short(inst)
                if blk and not _tb_holds(inst):
                    alert("tb", TB_NAME[inst], f"Held for your OK (not auto-approved): {blk}. {txt} — open Live → Futures", key=f"tbblk:{inst}:{k}")
                    continue
                A = A if A is not None else _tbr("answers.json", {}, inst)
                if A.get(k) is None:
                    A[k] = True; log("tb_auto_yes", inst=inst, key=k)
                    alert("tb", TB_NAME[inst], f"Auto-approved {k.replace(':', ' ')} ({'LIVE orders' if live else 'dry run'}). {txt}", key=f"tbauto:{inst}:{k}")
                continue
            alert("tb", TB_NAME[inst], f"Approve? {txt} — open Live → Futures{' (LIVE orders)' if live else ' (dry run)'}", key=f"tbask:{inst}:{k}")
        if A is not None:
            _tbw("answers.json", A, inst)
            P2 = {k: v for k, v in P.items() if not ((k.startswith("BUY:") or k.startswith("SELL:")) and not v.get("options") and A.get(k) is True)}
            _tbw("pending.json", P2, inst)


def _tb_holds(inst):
    """the bot already holds a position (a level then is a stop-and-reverse or exit, never new exposure)."""
    try:
        return bool((_tbr("status.json", {}, inst) or {}).get("pos"))
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ Automation: one switch for everything (24 Nov 2026)
# Amritpal: "automate stock buying as per our systems, Top Bottom, option trader, Top Bottom basket - keep emotions out, but I
# need control to switch to manual anytime". Parts:
#   stock_sell  each morning 09:16-09:40 IST: the plan's system exits for stocks you hold are sold (same checks as the Sell button)
#   stock_buy   each morning 09:20-09:45 IST (after the 09:09 morning check): the plan's buys that fit - same checks as the Buy
#               button, ranked order, buckets, slots, cash - keeping AUTO_CASH_RESERVE_PCT of the account in cash
#   Top Bottom  each instrument's own auto-approve switch (tb/<inst>/auto.json); option trader and Turtle MCX keep their switches
# MANUAL NOW (one tap, no password): every automatic ENTRY stops at once - stock buys/sells, Top Bottom auto-approve (all bots),
# option trader back to paper, Turtle markets disarmed. Open positions keep their stops and exits. What was on is remembered,
# and "Resume automation" (password + AUTO) switches exactly that back on.
# Margin watchdog (pledged portfolio + futures, claude/pledge-portfolio-plus-top-bottom-stress-test.md): every 10 minutes in
# market hours; alerts, and blocks NEW automatic futures entries and stock buys while a limit is broken.
AUTO_RESERVE = float(ENV.get("AUTO_CASH_RESERVE_PCT", "15")) / 100
FUT_CAP_X = float(ENV.get("FUT_CAP_X", "1.0"))        # futures exposure above this x the account: warning, no new auto futures entries
FUT_HARD_X = float(ENV.get("FUT_HARD_X", "1.3"))      # above this: red alert
AUTO_PARTS = ("stock_buy", "stock_sell", "mm_us", "mm_au", "stock_clean", "us_sys", "au_sys", "us_etf", "au_etf")   # us_etf / au_etf (7 Dec 2026): ETF ATH on moomoo   # us_sys / au_sys (6 Dec 2026): stock systems on moomoo   # stock_clean (5 Dec 2026): sells holdings no live system manages     # mm_*: Top Bottom on moomoo (US / ASX ETFs), tools/live_server/mm_tb.py
_MW = dict(t=0, d=None)
# 5 Dec 2026 (Amritpal: "margins on the expiry day or a day before [are] raised. I don't want a shortfall but still use pledged money to
# my advantage"; option bots may use "up to half" of the pledge): the margin in use is Angel's utiliseddebits (futures + options + MCX,
# not only SPAN); while a short F&O position expires today or on the next trading day it is counted EXP_BUF higher (expiry-day ELM /
# lost spread benefit), so the SEBI cash half is kept with room to spare before Angel raises it.
EXP_BUF = float(ENV.get("EXPIRY_MARGIN_BUF", "0.3"))
OPT_PLEDGE_PCT = 50.0


def _auto_path():
    return os.path.join(DATA, "automation.json")


def auto_cfg() -> dict:
    try:
        c = json.load(open(_auto_path()))
    except Exception:  # noqa: BLE001
        c = {}
    for k in AUTO_PARTS:
        c.setdefault(k, False)
    c.setdefault("done", {})
    return c


def _auto_save(c):
    os.makedirs(DATA, exist_ok=True); tmp = _auto_path() + ".tmp"; json.dump(c, open(tmp, "w")); os.replace(tmp, _auto_path())


def _tb_set_auto(inst, on):
    d = TB_DIRS[inst]
    if os.path.isdir(d):
        json.dump(dict(on=bool(on), at=time.time()), open(os.path.join(d, "auto.json"), "w"))


TB_RETIRED = {"nifty", "bel", "lt", "tmpv", "tcs"}   # 5 Dec 2026: Nifty dropped; the 4 stock-FUTURES sleeves replaced by the cash bots (BEL, L&T) or
# dropped (TMPV, TCS). deploy/autoupdate.sh switches each timer off once its bot is flat.


def auto_status() -> dict:
    c = auto_cfg(); tb = {}
    for inst, d in TB_DIRS.items():
        if inst in TB_RETIRED and not ((_tbr("status.json", {}, inst) or {}).get("pos") or 0):
            continue                                                            # shown only while a position is still open
        if os.path.isdir(d):
            tb[inst] = dict(name=TB_NAME.get(inst, inst), auto=tb_auto(inst), live=tb_live(inst), pos=(_tbr("status.json", {}, inst) or {}).get("pos") or 0)
    try:
        otr = bool(otr_job().live())
    except Exception:  # noqa: BLE001
        otr = None
    try:
        tm = tmcx_job().status(); tml = dict(live=bool(tm.get("live")), armed=sorted((tm.get("armed") or {}).keys()), auto=bool((tm.get("auto") or {}).get("on")))
    except Exception:  # noqa: BLE001
        tml = None
    on = [k for k in AUTO_PARTS if c.get(k)] + [f"tb_{i}" for i, v in tb.items() if v["auto"]] + (["opt_trader"] if otr else []) \
        + (["turtle"] if tml and (tml["armed"] or tml["auto"]) and tml["live"] else [])
    try:
        cdl = bool(condor_job().live())
    except Exception:  # noqa: BLE001
        cdl = None
    try:
        AL_ = alloc(); swl = {k: float(AL_.get(k, 0) or 0) > 0 for k in ("wk", "dc", "l2", "mom", "tf", "etf", "tl", "fr")}
    except Exception:  # noqa: BLE001
        swl = {}
    return dict(**{k: bool(c.get(k)) for k in AUTO_PARTS}, tb=tb, opt_trader_live=otr, turtle=tml, orders_live=is_live(), condor_live=cdl, swing_live=swl,
                crypto_set=[list(x) for x in c.get("crypto_set") or []],
                turtle_on=bool(tml and (tml["armed"] or tml["auto"]) and tml["live"]),
                any_on=bool(on), on=on, manual_at=c.get("manual_at"), snapshot=c.get("snapshot"), reserve_pct=AUTO_RESERVE * 100,
                fut_cap_x=FUT_CAP_X, margin=_MW.get("d"), done=c.get("done"))


@app.get("/api/auto")
def auto_get(_=Depends(auth)):
    return auto_status()


class AutoSet(BaseModel):
    part: str                 # stock_buy | stock_sell | resume
    on: bool = True
    password: str = ""
    confirm: str = ""


@app.post("/api/auto")
def auto_set(body: AutoSet, request: Request, _=Depends(auth)):
    """turning anything ON needs the app password + typing AUTO; OFF is one tap."""
    if body.part not in AUTO_PARTS + ("resume", "opt_trader", "turtle"):
        raise HTTPException(400, "unknown part")
    if body.on:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "AUTO":
            raise HTTPException(400, "type AUTO to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    c = auto_cfg()
    if body.part == "resume":
        S = c.get("snapshot") or {}
        for k in AUTO_PARTS:
            c[k] = bool(S.get(k))
        for inst in S.get("tb") or []:
            if inst in TB_DIRS:
                _tb_set_auto(inst, True)
        for k in S.get("swing_alloc") or []:
            try:
                _switch_one("alloc:" + k, True, c)
            except Exception as ex:  # noqa: BLE001
                log("auto_resume_swing", k=k, error=str(ex)[:120])
        if S.get("opt_trader"):
            otr_job().set_live(True)
        for name, a in (S.get("turtle") or {}).items():
            try:
                if name == "_auto":
                    tmcx_job().set_auto(True); continue
                tmcx_job().arm(name, a.get("lots", 1), True, a.get("mult"))
            except Exception as ex:  # noqa: BLE001
                log("auto_resume_turtle", name=name, error=str(ex)[:120])
        c["resumed_at"] = ist_now().isoformat(timespec="minutes"); _auto_save(c); log("auto_resume", snapshot=S)
        alert("auto", "AUTO", "Automation resumed: " + (", ".join(auto_status()["on"]) or "nothing was on"), key=f"auto:resume:{time.time():.0f}")
        return auto_status()
    if body.part == "opt_trader":                       # 24 Nov 2026: one switch page - the option trader's LIVE switch
        otr_job().set_live(bool(body.on)); log("auto_set", part="opt_trader", on=body.on); return auto_status()
    if body.part == "turtle":                           # Turtle ON = live + its markets armed; OFF = disarm all (remembered for ON)
        T = tmcx_job(); st = T.status(); armed = {k: dict(lots=v.get("lots", 1), mult=v.get("mult")) for k, v in (st.get("armed") or {}).items() if not v.get("auto")}
        if body.on:
            # 3 Dec 2026 (Amritpal: "Turtle is turning off again and again" / "it should automatically choose"): ON = live + auto-pick
            # (the server arms markets itself near their trigger, 1% of Rs 20 L a trade, max 3 open) + any markets you armed before
            want = {} if armed else {k: v for k, v in (c.get("turtle_last") or (c.get("snapshot") or {}).get("turtle") or {}).items() if not v.get("auto")}
            T.set_live(True)
            for name, a in want.items():
                T.arm(name, a.get("lots", 1), True, a.get("mult"))
            T.set_auto(True)
        else:
            if armed:
                c["turtle_last"] = armed; _auto_save(c)
            T.set_auto(False)                       # also disarms what auto-pick armed
            for name in armed:
                T.arm(name, 1, False)
        log("auto_set", part="turtle", on=body.on); return auto_status()
    c[body.part] = bool(body.on); _auto_save(c); log("auto_set", part=body.part, on=body.on)
    return auto_status()


@app.post("/api/auto/manual")
def auto_manual(_=Depends(auth)):
    """ONE TAP, no password: stop every automatic entry now. Open positions keep their stops and the bots' exits."""
    c = auto_cfg(); st = auto_status()
    snap = dict(**{k: bool(c.get(k)) for k in AUTO_PARTS}, tb=[i for i, v in st["tb"].items() if v["auto"]],
                opt_trader=bool(st.get("opt_trader_live")), turtle={})
    try:
        tm = tmcx_job().status(); snap["turtle"] = {k: dict(lots=v.get("lots", 1), mult=v.get("mult")) for k, v in (tm.get("armed") or {}).items() if not v.get("auto")}
    except Exception:  # noqa: BLE001
        pass
    if any([snap[k] for k in AUTO_PARTS] + [snap["tb"], snap["opt_trader"], snap["turtle"]]):
        c["snapshot"] = snap
        if snap["turtle"]:
            c["turtle_last"] = snap["turtle"]                               # remember what was on (an empty second tap doesn't wipe it)
    for k in AUTO_PARTS:
        c[k] = False
    for inst in TB_DIRS:
        try:
            _tb_set_auto(inst, False)
        except Exception as ex:  # noqa: BLE001
            log("auto_manual_tb", inst=inst, error=str(ex)[:120])
    try:
        otr_job().set_live(False)
    except Exception as ex:  # noqa: BLE001
        log("auto_manual_otr", error=str(ex)[:120])
    try:
        if (tmcx_job().status().get("auto") or {}).get("on"):
            snap["turtle"]["_auto"] = dict(lots=1, mult=None, auto=True); tmcx_job().set_auto(False)
    except Exception as ex:  # noqa: BLE001
        log("auto_manual_turtle", error=str(ex)[:120])
    for name in [k for k in snap["turtle"] if k != "_auto"]:
        try:
            tmcx_job().arm(name, 1, False)
        except Exception as ex:  # noqa: BLE001
            log("auto_manual_turtle", name=name, error=str(ex)[:120])
    try:                                                 # 5 Dec 2026: Weekly cup / Daily cup / 2nd landing back to paper (0%)
        cfg_ = _picks_cfg(); al_ = dict(cfg_.get("alloc") or {}) if cfg_.get("alloc_v") == ALLOC_V else {}
        on_ = [k for k in ("wk", "dc", "l2") if float(al_.get(k, 0) or 0) > 0]
        if on_:
            snap["swing_alloc"] = on_
            for k in on_:
                al_[k] = 0.0
            cfg_.update(alloc=al_, alloc_v=ALLOC_V); json.dump(cfg_, open(os.path.join(DATA, "picks.json"), "w"))
    except Exception as ex:  # noqa: BLE001
        log("auto_manual_swing", error=str(ex)[:120])
    try:                                                 # 3 Dec 2026: the India automatic GTT baskets go off too
        d5 = _b5_cfg()
        if ((d5.get("NSE") or {}).get("A") or {}).get("on"):
            d5["NSE"]["A"]["on"] = False; snap["basket5"] = True
            p5 = os.path.join(DATA, "basket5.json"); json.dump(d5, open(p5 + ".tmp", "w")); os.replace(p5 + ".tmp", p5)
    except Exception as ex:  # noqa: BLE001
        log("auto_manual_b5", error=str(ex)[:120])
    c["manual_at"] = ist_now().isoformat(timespec="minutes"); _auto_save(c); log("auto_manual", snapshot=snap)
    alert("auto", "MANUAL", "MANUAL mode: no automatic entries. Stock buys/sells, Top Bottom auto-approve, option trader (paper now) and Turtle "
          "are off. Open positions keep their stops. Resume automation from Live when you want it back.", key=f"auto:manual:{time.time():.0f}")
    return auto_status()


# ------------------------------------------------------------------ Kill switch (3 Dec 2026)
# Amritpal: "provide me a square off all bot positions button. And a kill button where everything on angel gets squared off ...
# it should also remove all orders including gtt". Two levels (India / Angel):
#   bots : every position the bots hold (Top Bottom, Turtle MCX, option trader) is closed, their open orders cancelled, their auto
#          switched off. Your own positions, holdings and other orders are not touched.
#   all  : MANUAL NOW, then EVERY open order and EVERY GTT on Angel cancelled, every futures / options / MCX / intraday position closed;
#          delivery holdings (and today's delivery buys) are sold only when `holdings` is ticked (a second typed confirmation).
# Closing = a marketable LIMIT 1% beyond the last price inside the day's band (SEBI 2026: no market orders), product as the position.
# A market that is shut gets no order (listed as "not sent: market closed"). Password + typed confirm; preview first; a summary alert
# a minute later with what filled and what is still open.
KILL_OPEN = {"MCX": ((9, 0), (23, 30))}


def _kill_open(exch, t=None):
    t = t or ist_now(); a, b = KILL_OPEN.get(exch, ((9, 15), (15, 30)))
    return t.weekday() < 5 and a <= (t.hour, t.minute) < b


def _bot_contracts():
    """tradingsymbol -> bot name, for positions the bots hold now."""
    out = {}
    for inst in TB_DIRS:
        try:
            st = _tbr("status.json", {}, inst) or {}
            if st.get("pos") and st.get("contract"):
                out[str(st["contract"])] = f"Top Bottom {TB_NAME.get(inst, inst)}"
        except Exception:  # noqa: BLE001
            pass
    try:
        for name, pos in (tmcx_job().st.get("pos") or {}).items():
            out[pos["contract"]["tsym"]] = f"Turtle {name}"
    except Exception:  # noqa: BLE001
        pass
    try:
        for t in otr_job().st.get("trades", []):
            if t.get("live_entry") is not None and t.get("live_exit") is None and t.get("tsym"):
                out[t["tsym"]] = "Option trader"
    except Exception:  # noqa: BLE001
        pass
    for nm in STRD_NAMES:
        try:
            for ts in strd_job(nm).contracts():
                out[ts] = f"Expiry straddle {nm.title()}"
        except Exception:  # noqa: BLE001
            pass
    try:
        for ts in putmom_job().contracts():
            out[ts] = "Put momentum"
    except Exception:  # noqa: BLE001
        pass
    try:
        for ts in condor_job().contracts():
            out[ts] = "Iron condor"
    except Exception:  # noqa: BLE001
        pass
    return out


_FNO_SYM = re.compile(r"\d.*(CE|PE|FUT)$")


def _is_fno(sym, exch=None):
    """an F&O / MCX contract (kept by the stocks-only exit) - by exchange when known, else by its trading symbol."""
    if exch:
        return str(exch).upper() not in ("NSE", "BSE")
    return bool(_FNO_SYM.search(str(sym or "").upper()))


def kill_plan(level, holdings=False):
    t = ist_now(); bots = _bot_contracts(); P = broker.all_positions(); O = broker.open_orders()
    if level == "stocks":                                  # 4 Dec 2026 (Amritpal: "I want to keep fno and options trades intact")
        holdings = True
    try:
        G = broker.gtt_list() if level in ("all", "stocks") else []
        if level == "stocks":
            G = [g_ for g_ in G if not _is_fno(g_.get("symbol"))]
    except Exception as ex:  # noqa: BLE001
        G = []; log("kill_gtt_list", error=str(ex)[:160])
    pos, orders = [], []
    for p in P:
        own = bots.get(p["tsym"])
        deliv = p["product"] in ("DELIVERY", "CNC")
        if level == "bots" and not own:
            continue
        if level == "all" and deliv and not holdings:
            continue
        if level == "stocks" and _is_fno(p["tsym"], p.get("exchange")):
            continue
        pos.append(dict(p, bot=own or "", side="SELL" if p["netqty"] > 0 else "BUY", open=_kill_open(p["exchange"], t)))
    for o in O:
        sym = str(o.get("symbol") or "")
        if level == "bots" and not any(sym == k or sym == k.replace("-EQ", "") for k in bots):
            continue
        if level == "stocks" and _is_fno(sym, o.get("exchange")):
            continue
        orders.append(o)
    hold = []; warn = None
    if level in ("all", "stocks") and holdings:
        acc = account_cached(30); have = {p["tsym"].replace("-EQ", "") for p in pos if p["exchange"] == "NSE"}
        hold = [dict(symbol=h["symbol"], qty=h["qty"], ltp=h.get("ltp")) for h in acc.get("holdings") or [] if h["qty"] > 0 and h["symbol"] not in have]
        coll = float((acc.get("rms") or {}).get("collateral") or 0)
        fo_open = [p for p in P if _is_fno(p["tsym"], p.get("exchange"))]
        if coll > 0 and level == "stocks":
            warn = (f"Rs {coll:,.0f} of pledged shares back your F&O margin. Selling them removes that margin: with F&O positions open "
                    f"({len(fo_open)} now) Angel may need the same amount in cash, or square off / charge a shortfall penalty. Angel may also "
                    "reject a sell of pledged shares until they are unpledged - add cash or unpledge first if you keep the F&O trades.")
    word = {"all": "KILL", "stocks": "SELL ALL STOCKS"}.get(level, "SQUARE OFF")
    auto_txt = {"all": "MANUAL NOW: every automatic entry stops",
                "stocks": "stock automation off (auto stock buys / sells, auto baskets); F&O, options, MCX bots and crypto keep running"}.get(
        level, "bots' auto off: Top Bottom auto-approve, option trader to paper, Turtle disarmed")
    return dict(level=level, holdings=bool(holdings), positions=pos, orders=orders, gtts=G, sell_holdings=hold, margin_warning=warn,
                confirm=word, ist=t.isoformat(timespec="minutes"), automation=auto_txt)


class KillBody(BaseModel):
    level: str = "bots"
    holdings: bool = False
    password: str = ""
    confirm: str = ""
    confirm_holdings: str = ""


@app.post("/api/kill/preview")
def kill_preview(body: KillBody, _=Depends(auth)):
    if body.level not in ("bots", "all", "stocks"):
        raise HTTPException(400, "level is bots, all or stocks")
    try:
        return kill_plan(body.level, body.holdings and body.level == "all")
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't read your Angel account: {angel_msg(ex)}")


@app.post("/api/kill")
def kill_run(body: KillBody, request: Request, _=Depends(auth)):
    if body.level not in ("bots", "all", "stocks"):
        raise HTTPException(400, "level is bots, all or stocks")
    ip = request.client.host if request.client else "?"; n, t0 = FAILS.get(ip, (0, 0))
    if n >= 5 and time.time() - t0 < 900:
        raise HTTPException(429, "too many attempts, wait 15 minutes")
    want = {"all": "KILL", "stocks": "SELL ALL STOCKS"}.get(body.level, "SQUARE OFF")
    if body.confirm.strip().upper() != want:
        raise HTTPException(400, f"type {want} to confirm")
    if not check_pw(body.password):
        FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    hold = bool(body.holdings and body.level == "all") or body.level == "stocks"
    if hold and body.level == "all" and body.confirm_holdings.strip().upper() != "SELL HOLDINGS":
        raise HTTPException(400, "type SELL HOLDINGS to sell your delivery holdings too")
    res = dict(level=body.level, cancelled=[], gtt_cancelled=[], sent=[], not_sent=[], holdings_sent=[], errors=[], dry=not is_live())
    # 1. automation off first, so nothing re-enters while we close
    try:
        if body.level == "stocks":                     # stocks only: F&O / options / MCX bots and crypto keep running
            c = auto_cfg(); c["stock_buy"] = False; c["stock_sell"] = False; _auto_save(c)
            d = _b5_cfg()
            if ((d.get("NSE") or {}).get("A") or {}).get("on"):
                d["NSE"]["A"]["on"] = False; pth = os.path.join(DATA, "basket5.json"); tmp = pth + ".tmp"; json.dump(d, open(tmp, "w")); os.replace(tmp, pth)
        elif body.level == "all":
            auto_manual(True)
        else:
            for inst in TB_DIRS:
                _tb_set_auto(inst, False)
            otr_job().set_live(False)
        if body.level != "stocks":
            for nm in STRD_NAMES:
                strd_job(nm).set_live(False); strd_job(nm).kill_handover("kill switch" if body.level == "all" else "square-off from the app")
            condor_job().set_live(False); condor_job().kill_handover("kill switch" if body.level == "all" else "square-off from the app")
            putmom_job().set_live(False); putmom_job().kill_handover("kill switch" if body.level == "all" else "square-off from the app")
    except Exception as ex:  # noqa: BLE001
        res["errors"].append(f"automation: {str(ex)[:100]}")
    try:
        P = kill_plan(body.level, hold)
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't read your Angel account: {angel_msg(ex)}")
    live = is_live()
    # 2. cancel orders (and every GTT for the full kill)
    for o in P["orders"]:
        try:
            if live:
                broker.cancel_order(o["id"], o.get("variety") or "NORMAL")
            res["cancelled"].append(f"{o.get('symbol')} {o.get('side')} ({o['id']})")
        except Exception as ex:  # noqa: BLE001
            res["errors"].append(f"cancel {o.get('symbol')} {o['id']}: {angel_msg(ex)[:80]}")
    for g_ in P["gtts"]:
        try:
            if live:
                broker.gtt_cancel(g_["id"], g_["symbol"])
            res["gtt_cancelled"].append(f"{g_['symbol']} {g_.get('side')} {g_.get('qty')} @ {g_.get('trigger')}")
        except Exception as ex:  # noqa: BLE001
            res["errors"].append(f"GTT {g_['symbol']} {g_['id']}: {angel_msg(ex)[:80]}")
    # 3. close positions (open markets only)
    sent = {}
    for p in P["positions"]:
        lab = f"{p['tsym']} {p['side']} {abs(p['netqty'])}" + (f" ({p['bot']})" if p["bot"] else "")
        if not p["open"]:
            res["not_sent"].append(lab + " - market closed: close it at the next open"); continue
        try:
            if live:
                oid, px = broker.square_off_order(p)
                sent[oid] = p; res["sent"].append(f"{lab} limit {px} ({oid})")
            else:
                res["sent"].append(lab + " (dry run: not sent)")
        except Exception as ex:  # noqa: BLE001
            res["errors"].append(f"{lab}: {angel_msg(ex)[:100]}")
    for h in P["sell_holdings"]:
        lab = f"{h['symbol']} SELL {h['qty']} (holding)"
        if not _kill_open("NSE"):
            res["not_sent"].append(lab + " - market closed"); continue
        try:
            if live:
                oid = broker.place(broker.params(h["symbol"], "SELL", h["qty"], (h.get("ltp") or broker.ltp(h["symbol"])) * 0.99))
                res["holdings_sent"].append(f"{lab} ({oid})")
            else:
                res["holdings_sent"].append(lab + " (dry run)")
        except Exception as ex:  # noqa: BLE001
            res["errors"].append(f"{lab}: {angel_msg(ex)[:100]}")
    # 4. the bots' own records: Turtle positions booked + disarmed now (the app closed them); TB bots see the account flat within
    #    ~2 minutes and stand down by themselves (closed_outside); the option trader's exit sells only what Angel still holds.
    try:
        px = {p["tsym"]: p.get("ltp") for p in P["positions"]}
        if body.level == "stocks":
            raise StopIteration
        if body.level == "all" or any(str(p["bot"]).startswith("Turtle") for p in P["positions"]):
            tmcx_job().kill_clear(px, "square-off from the app" if body.level == "bots" else "kill switch")
    except StopIteration:
        pass
    except Exception as ex:  # noqa: BLE001
        res["errors"].append(f"Turtle record: {str(ex)[:80]}")
    for inst in (TB_DIRS if body.level != "stocks" else ()):
        try:
            C = _tbr("commands.json", [], inst); C.append("/stop"); _tbw("commands.json", C, inst)
        except Exception:  # noqa: BLE001
            pass
    log("kill", **{k: v for k, v in res.items()})

    def follow():                                         # a minute later: what filled, what is still open; then the option trader
        time.sleep(60)
        try:
            om = broker.order_map(); left = []
            for oid, p in sent.items():
                st_ = str((om.get(oid) or {}).get("status", "")).lower()
                if st_ != "complete":
                    left.append(f"{p['tsym']} ({st_ or 'unknown'})")
            if not left and body.level != "stocks":       # only when everything filled: the trader then finds nothing to sell (no double sell)
                try:
                    otr_job().flat_all()
                except Exception:  # noqa: BLE001
                    pass
            alert("auto", {"all": "KILL", "stocks": "EXIT STOCKS"}.get(body.level, "SQUARE OFF"),
                  (f"{len(sent) - len(left)} of {len(sent)} square-offs filled." if sent else "No positions to close.")
                  + (f" STILL OPEN: {', '.join(left)} - close them in Angel." if left else "")
                  + (f" Cancelled {len(res['cancelled'])} orders, {len(res['gtt_cancelled'])} GTTs." if (res["cancelled"] or res["gtt_cancelled"]) else ""),
                  key=f"kill:{time.time():.0f}")
        except Exception as ex:  # noqa: BLE001
            alert("auto", "KILL", f"Kill follow-up couldn't read Angel ({str(ex)[:60]}) - check Angel's order book and positions.", key=f"killx:{time.time():.0f}")
    if live and (sent or res["cancelled"] or res["holdings_sent"]):
        threading.Thread(target=follow, daemon=True).start()
    return res


def margin_check(force=False):
    """futures exposure vs account value, and the SEBI cash half of the F&O margin. Cached 10 minutes."""
    if not force and _MW["d"] is not None and time.time() - _MW["t"] < 600:
        return _MW["d"]
    acc = account_cached(30 if force else 300); rms = acc.get("rms") or {}
    try:
        fo = broker.fo_positions()
    except Exception as ex:  # noqa: BLE001
        log("margin_check", error=str(ex)[:160]); fo = []
    fut = [p for p in fo if str(p.get("itype") or "").startswith("FUT")]
    notional = sum(abs(p["netqty"]) * (p.get("ltp") or 0) for p in fut)
    value = (acc.get("holdings_value") or 0) + (acc.get("positions_value") or 0) + max(0.0, acc.get("cash") or 0)
    span = float(rms.get("utilisedspan") or 0); used = float(rms.get("utiliseddebits") or 0)
    margin = max(used, span, 0.12 * notional)                # 5 Dec 2026: all margin in use (Angel's utiliseddebits), not only futures
    near = _near_expiry(fo)
    margin_x = margin * (1 + EXP_BUF) if near else margin
    cash = float(acc.get("cash") or 0)
    x = notional / value if value else 0.0
    issues = []
    if cash < 0:
        issues.append(f"cash is negative ({cash:,.0f}): futures losses are being funded by a debit")
    elif margin and cash < 0.5 * margin_x and cash_half():
        issues.append(f"cash {cash:,.0f} is below half the F&O margin ({0.5 * margin_x:,.0f}"
                      + (f", incl. +{EXP_BUF * 100:.0f}% for {', '.join(near[:3])} expiring" if near else "") + ") - SEBI's cash part; top up, close or sell a holding")
    # 9 Dec 2026: overnight Angel answers with an empty account (no cash, holdings, positions or margin). That read used to pass
    # every check, so three Top Bottom shorts were auto-approved at 00:02 IST after being held at 15:35 for cash. A blank read
    # now holds automatic entries and buys until a real reading arrives.
    blank = not value and not cash and not margin and not fo
    if blank:
        issues.append("Angel's account read came back empty (overnight or logged out), so cash and margin can't be checked yet")
    cash_issue = "; ".join(issues)
    if x > FUT_HARD_X:
        issues.append(f"futures exposure {x:.2f}x the account (red line {FUT_HARD_X:.1f}x)")
    elif x > FUT_CAP_X:
        issues.append(f"futures exposure {x:.2f}x the account (limit {FUT_CAP_X:.1f}x)")
    d = dict(at=ist_now().isoformat(timespec="minutes"), account=round(value), cash=round(cash), collateral=round(float(rms.get("collateral") or 0)),
             fut_value=round(notional), fut_x=round(x, 2), margin=round(margin), cash_need=round(0.5 * margin_x), n_fut=len(fut), near_expiry=near,
             margin_expiry=round(margin_x), used=round(used),
             reserve_now=round(cash / value * 100, 1) if value else None, issues=issues, block="; ".join(issues), cash_block=cash_issue)
    _MW.update(t=time.time(), d=d)
    if issues and not blank:
        alert("margin", "MARGIN", "Margin watch: " + " · ".join(issues) + ". New automatic futures entries are on hold"
              + (" and so are automatic stock buys." if cash_issue else "."),
              key=f"margin:{ist_now().date()}:{'|'.join(i.split(' ')[0] for i in issues)}")
    return d


def _near_expiry(fo, today=None):
    """F&O / MCX positions with a SHORT leg expiring today or on the next trading day (their margin rises on and before expiry)."""
    today = today or ist_now().date(); nxt = today + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    out = []
    for p in fo or []:
        try:
            e = datetime.strptime(str(p.get("expiry") or "").upper()[:9], "%d%b%Y").date()
        except Exception:  # noqa: BLE001
            continue
        if today <= e <= nxt and any(q["netqty"] < 0 for q in fo if q.get("expiry") == p.get("expiry")):
            nm = str(p.get("name") or p.get("tsym") or "")[:12]
            if nm not in out:
                out.append(nm)
    return out


def opt_pledge_pct() -> float:
    try:
        return max(0.0, min(100.0, float(auto_cfg().get("opt_pledge_pct", OPT_PLEDGE_PCT))))
    except Exception:  # noqa: BLE001
        return OPT_PLEDGE_PCT


def cash_half() -> bool:
    """9 Dec 2026 (Amritpal: "Count on pledge"): True (default) keeps SEBI's cash half (new F&O margin <= 2 x cash, else Angel charges
    interest on the cash shortfall). Off = the bots count the pledge like Angel's trading balance does (cash + the pledge share set in
    Auto); the cash-half warning then no longer holds futures entries or stock buys."""
    return bool(auto_cfg().get("cash_half", True))


def fo_room(force=False) -> dict:
    """5 Dec 2026: how much NEW F&O margin the bots may take now. Two limits, the lower wins:
      - SEBI cash half: total margin (x 1 + EXP_BUF near expiry) <= 2 x ledger cash;
      - your pledge budget: total margin <= ledger cash + opt_pledge_pct% of the pledge margin.
    room = that limit - margin in use (never below 0)."""
    d = margin_check(force) or {}
    acc = account_cached(30 if force else 300); rms = acc.get("rms") or {}
    cash = max(0.0, float(acc.get("cash") or 0)); pledge = float(rms.get("collateral") or 0)
    used = float(d.get("margin") or 0); buf = 1 + (EXP_BUF if d.get("near_expiry") else 0)
    pct = opt_pledge_pct(); by_cash = 2 * cash / buf; by_pledge = cash + pct / 100 * pledge
    ch = cash_half(); limit = min(by_cash, by_pledge) if ch else by_pledge
    return dict(cash=round(cash), pledge=round(pledge), used=round(used), pledge_pct=pct, limit=round(limit), by_cash=round(by_cash), cash_half=ch,
                by_pledge=round(by_pledge), room=round(max(0.0, limit - used)), near_expiry=d.get("near_expiry") or [], buf=buf - 1)


CLEAN_KEEP = os.path.join(DATA, "clean_keep.json")


def clean_keep() -> dict:
    """6 Dec 2026 (Amritpal: "see chart here for each and decide to skip sell if needed"): holdings you chose to KEEP - the 09:17
    clean-up never sells them until you tap Sell again."""
    try:
        return json.load(open(CLEAN_KEEP))
    except Exception:  # noqa: BLE001
        return {}


class CleanKeep(BaseModel):
    symbol: str
    keep: bool = True


@app.post("/api/auto/clean_keep")
def clean_keep_set(body: CleanKeep, _=Depends(auth)):
    k = clean_keep(); sym = body.symbol.upper().strip()
    if body.keep:
        k[sym] = ist_now().strftime("%Y-%m-%d %H:%M")
    else:
        k.pop(sym, None)
    os.makedirs(DATA, exist_ok=True); json.dump(k, open(CLEAN_KEEP, "w")); log("clean_keep", symbol=sym, keep=body.keep)
    return dict(keep=k)


def clean_candidates(acc=None, kept=False) -> list:
    """5 Dec 2026 (Amritpal: "Auto-sell non-system holdings"): Angel holdings that no LIVE system manages -> whole holding sold by the
    stock_clean auto part at 09:17 IST. Sold: not in the journal, "My pick", or a system switched off (0% in Systems & allocation).
    Never: ETFs, the Top Bottom cash bots' shares (BANKBEES / BEL / L&T), baskets, Momentum / Trend 9/21 and other live systems."""
    acc = acc or account_cached(60); J = journal(); AL = alloc(); out = []; KP = clean_keep()
    cash_syms = {v[1] for v in TB_CASH.values()}
    for h in acc.get("holdings") or []:
        sym = h["symbol"]; q = int(h.get("qty") or 0)
        if q <= 0 or sym in cash_syms or is_etf(sym):
            continue
        e = J.get(sym) if not sym.startswith("_") else None
        why = None
        if not e or e.get("state") not in ("open", "pending", "exiting"):
            why = "no system"
        elif e.get("state") == "exiting":
            continue
        else:
            sysn = e.get("system") or ""; b = SYS_BUCKET.get(sysn)
            if sysn == "My pick":
                why = "My pick"
            elif b and float(AL.get(b, 0) or 0) <= 0:
                why = f"{sysn} (system switched off)"
        if why and (sym in KP) == kept:
            out.append(dict(symbol=sym, qty=q, ltp=h.get("ltp"), avg=h.get("avg"), value=round(q * float(h.get("ltp") or 0)), pnl=h.get("pnl"), why=why,
                            kept=KP.get(sym)))
    return out


@app.get("/api/capital")
def capital_get(_=Depends(auth)):
    """5 Dec 2026 (Amritpal: "Cash, pledged amount all should be clearly shown"): the money picture for the Auto page."""
    try:
        acc = account_cached(30)
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't read your Angel account: {angel_msg(ex)}")
    rms = acc.get("rms") or {}; R = fo_room(True); M = _MW.get("d") or {}
    hold = float(acc.get("holdings_value") or 0) + float(acc.get("positions_value") or 0); cash = float(acc.get("cash") or 0)
    try:
        fo = broker.fo_positions(); mtm = sum(float(p.get("pnl") or 0) for p in fo)
    except Exception:  # noqa: BLE001
        fo = []; mtm = 0.0
    # 5 Dec 2026 (Amritpal: "that's not my cash that I put in. That's credit"): premium from options you SOLD sits in Angel's ledger, but
    # buying them back costs money. Your own cash = ledger + what the open options are worth now (longs +, shorts -) + the futures'
    # unsettled P&L. The ledger itself stays the figure for SEBI's cash half (Angel counts the premium there).
    # 5 Dec 2026: an option = instrument type OPT* or option type CE / PE. Angel gives futures an option type too ("XX"), which counted
    # the short crude future's full value (Rs 1.54 L) as option credit and showed Your cash at -1.46 L.
    isopt = lambda p: str(p.get("itype") or "").upper().startswith("OPT") or str(p.get("opt") or "").upper() in ("CE", "PE")  # noqa: E731
    opt_val = sum(p["netqty"] * float(p.get("ltp") or 0) for p in fo if isopt(p))
    fut_pnl = sum(float(p.get("pnl") or 0) for p in fo if not isopt(p))
    own = cash + opt_val + fut_pnl
    C = clean_candidates(acc)
    # 9 Dec 2026 (Amritpal, 01:49 IST: "Why capital shows zero here"): overnight Angel's session lapses / its back office is down and the
    # account reads all zeros. Show the last real reading (marked) instead of a wall of Rs 0.00 L.
    if not (hold or cash or float(rms.get("collateral") or 0) or fo):
        try:
            last = json.load(open(os.path.join(DATA, "capital_last.json")))
            if time.time() - float(last.get("_t", 0)) < 4 * 86400:
                last.update(stale=True, stale_note=f"Angel returned no account data at {ist_now().strftime('%H:%M')} IST (overnight its session lapses and "
                            f"its systems are down) - showing the last reading, {last.get('at', '')[:16].replace('T', ' ')} IST. Live figures return after Angel's morning login.")
                return last
        except Exception:  # noqa: BLE001
            pass
    out = _capital_dict(acc, rms, R, M, hold, cash, fo, mtm, isopt, opt_val, fut_pnl, own, C)
    try:
        tmp = os.path.join(DATA, "capital_last.json.tmp"); json.dump(dict(out, _t=time.time()), open(tmp, "w")); os.replace(tmp, os.path.join(DATA, "capital_last.json"))
    except Exception:  # noqa: BLE001
        pass
    return out


def _capital_dict(acc, rms, R, M, hold, cash, fo, mtm, isopt, opt_val, fut_pnl, own, C):
    return dict(at=ist_now().isoformat(timespec="minutes"), cash=round(own), ledger=round(cash), opt_value=round(opt_val), fut_pnl=round(fut_pnl),
                holdings=round(hold), fo_mtm=round(mtm), total=round(own + hold),
                pledge=round(float(rms.get("collateral") or 0)), used=R["used"], free=round(float(rms.get("availablecash") or 0)),
                cash_need=M.get("cash_need"), shortfall=round(max(0.0, float(M.get("cash_need") or 0) - cash)), near_expiry=R["near_expiry"],
                exp_buf=EXP_BUF, opt=R, fo=[dict(tsym=p["tsym"], netqty=p["netqty"], ltp=p.get("ltp"), pnl=round(p.get("pnl") or 0), expiry=p.get("expiry"),
                                                   opt=isopt(p),
                                                   value=round(p["netqty"] * float(p.get("ltp") or 0)) if isopt(p) else round(p.get("pnl") or 0)) for p in fo],
                clean=C, clean_value=sum(x["value"] for x in C), stock_clean=bool(auto_cfg().get("stock_clean")))


class OptPledge(BaseModel):
    pct: float | None = None
    cash_half: bool | None = None


@app.post("/api/capital/opt_pledge")
def opt_pledge_set(body: OptPledge, _=Depends(auth)):
    """share of the pledge margin the option / futures bots may use for NEW entries (0-100%). The cash half is always kept."""
    if body.pct is not None and not 0 <= body.pct <= 100:
        raise HTTPException(400, "0-100%")
    c = auto_cfg()
    if body.pct is not None:
        c["opt_pledge_pct"] = float(body.pct)
    if body.cash_half is not None:
        c["cash_half"] = bool(body.cash_half)
    _auto_save(c); log("opt_pledge", pct=body.pct, cash_half=body.cash_half); _MW["t"] = 0
    return fo_room(True)


class AllLive(BaseModel):
    password: str = ""
    confirm: str = ""


@app.post("/api/auto/all")
def auto_all(body: AllLive, request: Request, _=Depends(auth)):
    """5 Dec 2026 (Amritpal: "Think of it as one button and everything goes live"): one password + LIVE turns on every system he
    trades: live orders, stock buys / sells / clean-up, India baskets (if their capital is set), Top Bottom cash + MCX bots (live +
    auto-approve; the Bank Nifty FUTURES bot is left as it is), option trader, Turtle (auto-pick), condors (live; "ask me before live
    orders" stays as set), moomoo US / ASX, and the crypto bots that were live before. Pause all (one tap) still stops every entry."""
    if not ALLOW_APP_LIVE:
        raise HTTPException(403, "switching to live from the app is turned off on the server (ALLOW_APP_LIVE=0)")
    ip = request.client.host if request.client else "?"
    n, t0 = FAILS.get(ip, (0, 0))
    if n >= 5 and time.time() - t0 < 900:
        raise HTTPException(429, "too many attempts, wait 15 minutes")
    if body.confirm.strip().upper() != "LIVE":
        raise HTTPException(400, "type LIVE to confirm")
    if not check_pw(body.password):
        FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    FAILS.pop(ip, None); done, skipped = [], []
    set_live(True); done.append("live orders")
    c = auto_cfg()
    for k in AUTO_PARTS:
        c[k] = True
    _auto_save(c); done.append("stock buys / sells / clean-up, moomoo US + ASX")
    try:
        d5 = _b5_cfg(); a5 = (d5.get("NSE") or {}).get("A") or {}
        if a5.get("capital"):
            d5.setdefault("NSE", {})["A"] = dict(a5, on=True); p5 = os.path.join(DATA, "basket5.json")
            json.dump(d5, open(p5 + ".tmp", "w")); os.replace(p5 + ".tmp", p5); done.append("India baskets")
        else:
            skipped.append("India baskets (set their capital in Trade Live > Baskets)")
    except Exception as ex:  # noqa: BLE001
        skipped.append(f"India baskets ({str(ex)[:60]})")
    for inst, d in TB_DIRS.items():
        if inst in TB_RETIRED or inst == "bn" or not os.path.isdir(d):
            continue
        try:
            json.dump(dict(live=True, at=time.time()), open(os.path.join(d, "mode.json"), "w")); _tb_set_auto(inst, True)
            done.append(f"Top Bottom {TB_NAME.get(inst, inst)}")
        except Exception as ex:  # noqa: BLE001
            skipped.append(f"Top Bottom {inst} ({str(ex)[:60]})")
    for name, fn in (("option trader", lambda: otr_job().set_live(True)), ("Turtle", lambda: (tmcx_job().set_live(True), tmcx_job().set_auto(True))),
                     ("condors", lambda: condor_job().set_live(True))):
        try:
            fn(); done.append(name)
        except Exception as ex:  # noqa: BLE001
            skipped.append(f"{name} ({str(ex)[:60]})")
    jobs = {"kb4": kb4_job, "st4": st4_job, "ema": ema_job, "sq": sq_job, "ut": cut_job, "kb": kb_job, "ctb": ctb_job}
    if "crypto_set" not in c:
        c["crypto_set"] = _crypto_set_now(); _auto_save(c)
    for key, coin in (c.get("crypto_set") or []):
        try:
            j = jobs[key](); cur = j._lcfg(coin)
            if not cur.get("on"):
                own = _crypto_live_owner(coin)
                if own and own.split(" (")[0] != CRYPTO_NAME.get(key):
                    skipped.append(f"crypto {key} {coin} ({own} is live on {coin})"); continue
                j.set_live(coin, True, **({"books": cur.get("books")} if key == "sq" and cur.get("books") else {}))
            done.append(f"crypto {key} {coin}")
        except Exception as ex:  # noqa: BLE001
            skipped.append(f"crypto {key} {coin} ({str(ex)[:60]})")
    log("auto_all", done=done, skipped=skipped)
    alert("auto", "AUTO", "Everything live: " + ", ".join(done) + (". Not switched: " + "; ".join(skipped) if skipped else ""), key=f"auto:all:{time.time():.0f}")
    return dict(ok=True, done=done, skipped=skipped, status=auto_status())


CRYPTO_NAME = {"ctb": "Top Bottom", "ut": "UT Bot", "kb": "Kalman Bands", "kb4": "Kalman 4-hour", "st4": "Supertrend 4-hour", "ema": "EMA 10/20 daily",
               "sq": "ETH squeeze"}
CRYPTO_ROWS = {"crypto_dcx": "ctb", "crypto_ut": "ut", "crypto_kb": "kb", "crypto_kb4": "kb4", "crypto_st4": "st4", "crypto_ema": "ema", "crypto_sq": "sq", "crypto_sq15": "sq"}


def _crypto_jobs():
    return {"ctb": ctb_job, "ut": cut_job, "kb": kb_job, "kb4": kb4_job, "st4": st4_job, "ema": ema_job, "sq": sq_job}


def _switch_one(rid, on, c):
    """5 Dec 2026 (Amritpal: "tick mark selection and select all to go live"): one Auto row on / off. Returns a short text.
    ON: the same effect as that row's own switch (Top Bottom = live + auto-approve; condors / option trader / Turtle = live; crypto =
    the coins it was live on before). OFF: no new entries; open positions keep their stops / exits."""
    if rid in AUTO_PARTS:
        c[rid] = bool(on); return rid
    if rid == "b5":
        d5 = _b5_cfg(); a5 = (d5.get("NSE") or {}).get("A") or {}
        if on and not a5.get("capital"):
            raise ValueError("set the baskets' capital first (Trade Live > Baskets)")
        d5.setdefault("NSE", {})["A"] = dict(a5, on=bool(on)); p5 = os.path.join(DATA, "basket5.json")
        json.dump(d5, open(p5 + ".tmp", "w")); os.replace(p5 + ".tmp", p5); return "baskets"
    if rid.startswith("tb:"):
        inst = rid[3:]; d = TB_DIRS.get(inst)
        if not d or not os.path.isdir(d):
            raise ValueError("bot not installed")
        if on:
            json.dump(dict(live=True, at=time.time()), open(os.path.join(d, "mode.json"), "w"))
        _tb_set_auto(inst, on); return f"Top Bottom {TB_NAME.get(inst, inst)}"
    if rid.startswith("alloc:"):           # 5 Dec 2026: Weekly cup / Daily cup / 2nd landing - live = automatic buys (100%), off = paper
        bk = rid[6:]
        if bk not in ("wk", "dc", "l2", "mom", "tf", "etf", "tl", "fr"):         # 6 Dec 2026: Momentum and Trend 9/21 get their own Auto rows too
            raise ValueError("unknown system")
        cfg = _picks_cfg(); al = dict(cfg.get("alloc") or {}) if cfg.get("alloc_v") == ALLOC_V else {}
        al[bk] = (FR_ON_PCT if bk == "fr" else 100.0) if on else 0.0; cfg.update(alloc=al, alloc_v=ALLOC_V, at=time.time())
        json.dump(cfg, open(os.path.join(DATA, "picks.json"), "w")); return {"wk": "Weekly cup", "dc": "Daily cup", "l2": "2nd landing", "mom": "Momentum", "tf": "Trend 9/21", "etf": "ETFs", "tl": "Weekly trendline", "fr": "Factor rotation"}[bk]
    if rid == "opt_trader":
        otr_job().set_live(bool(on)); return "option trader"
    if rid == "turtle":
        T = tmcx_job()
        if on:
            T.set_live(True); T.set_auto(True)
        else:
            T.set_auto(False)
        return "Turtle"
    if rid == "condor":
        condor_job().set_live(bool(on)); return "condors"
    if rid in ("straddle", "straddle_sx"):     # 10 Dec 2026 (Amritpal: "Put them here. I want to put on live")
        nm = "SENSEX" if rid == "straddle_sx" else "NIFTY"
        strd_job(nm).set_live(bool(on)); log("straddle_mode", name=nm, live=bool(on), via="auto")
        return f"expiry straddle {nm.title()}"
    if rid in CRYPTO_ROWS:
        key = CRYPTO_ROWS[rid]; j = _crypto_jobs()[key]()
        if "crypto_set" not in c:
            c["crypto_set"] = _crypto_set_now()
        if not on:
            for coin, v in (j.st.get("live") or {}).items():
                if (v or {}).get("on"):
                    j.set_live(coin, False)
            return f"crypto {key}"
        coins = [coin for k, coin in (tuple(x) for x in c.get("crypto_set") or []) if k == key]
        if not coins:
            raise ValueError("open its card once to choose the coin and size")
        for coin in coins:
            cur = (j.st.get("live") or {}).get(coin) or {}
            if cur.get("on"):
                continue
            own = _crypto_live_owner(coin)
            if own and own.split(" (")[0] != CRYPTO_NAME.get(key):
                raise ValueError(f"{own} is live on {coin}")
            j.set_live(coin, True, **({"books": cur.get("books")} if key == "sq" and cur.get("books") else {}))
        return f"crypto {key} {'/'.join(coins)}"
    raise ValueError("unknown row")


class AutoSetMany(BaseModel):
    ids: list[str]
    on: bool
    password: str = ""
    confirm: str = ""


@app.post("/api/auto/set")
def auto_set_many(body: AutoSetMany, request: Request, _=Depends(auth)):
    """the ticked Auto rows ON (app password + LIVE, also switches Live orders on) or OFF (one tap)."""
    if not body.ids:
        raise HTTPException(400, "tick at least one system")
    if body.on:
        if not ALLOW_APP_LIVE:
            raise HTTPException(403, "switching to live from the app is turned off on the server (ALLOW_APP_LIVE=0)")
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "LIVE":
            raise HTTPException(400, "type LIVE to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
        FAILS.pop(ip, None); set_live(True)
    c = auto_cfg(); done, skipped = [], []
    for rid in dict.fromkeys(body.ids):
        try:
            done.append(_switch_one(rid, body.on, c))
        except Exception as ex:  # noqa: BLE001
            skipped.append(f"{rid}: {str(ex)[:80]}")
    _auto_save(c); log("auto_set_many", ids=body.ids, on=body.on, done=done, skipped=skipped)
    if body.on:
        alert("auto", "AUTO", "Live: " + ", ".join(done) + (". Not switched: " + "; ".join(skipped) if skipped else ""), key=f"auto:set:{time.time():.0f}")
    return dict(ok=True, done=done, skipped=skipped, status=auto_status())


def _crypto_set_now():
    """the crypto bots live now (key, coin) - remembered so Go live turns the same ones back on."""
    out = []
    for key, fn in (("kb4", kb4_job), ("st4", st4_job), ("ema", ema_job), ("sq", sq_job), ("ut", cut_job), ("kb", kb_job), ("ctb", ctb_job)):
        try:
            for coin, v in ((fn().st.get("live") or {}) if hasattr(fn(), "st") else {}).items():
                if (v or {}).get("on"):
                    out.append((key, coin))
        except Exception:  # noqa: BLE001
            pass
    return out


def margin_block(key="block") -> str:
    """'block': anything broken (holds new automatic futures entries); 'cash_block': only the cash problems (holds stock buys)."""
    try:
        d = _MW.get("d") if _MW.get("d") is not None and time.time() - _MW["t"] < 1800 else margin_check()
        return (d or {}).get(key) or ""
    except Exception:  # noqa: BLE001
        return ""


@app.get("/api/margin")
def margin_get(_=Depends(auth)):
    return margin_check(force=True)


BUY_UNTIL = (14, 30)        # 7 Dec 2026: the last time (IST) waiting buys / baskets are placed once cash is released


def _auto_retry_or_give_up(c, what, day, hm, until, ex):
    """19 Dec 2026 (audit): the morning auto sells / buys / clean-up could not read Angel - retried every minute until `until`; then one
    alert that it did not run today."""
    log(f"auto_{what}_retry", error=str(ex)[:160])
    if hm >= until:
        c.setdefault("done", {})[what] = day; _auto_save(c)
        alert("auto", "AUTO", f"Automatic {what}s did NOT run today: Angel could not be read ({angel_msg(ex)[:100]}). Check the app's Live page.",
              key=f"auto{what}fail:{day}")


def auto_trade():
    """the morning automatic sells / buys (once a day each). Same order() path and checks as the app's buttons."""
    t = ist_now(); c = auto_cfg(); day = t.date().isoformat(); hm = (t.hour, t.minute)
    if t.weekday() >= 5 or not (c["stock_buy"] or c["stock_sell"] or c.get("stock_clean")):
        return
    done = c.setdefault("done", {})
    if c.get("stock_clean") and (9, 17) <= hm <= (9, 40) and done.get("clean") != day:
        try:
            cands = clean_candidates()
        except Exception as ex:  # noqa: BLE001
            _auto_retry_or_give_up(c, "clean", day, hm, (9, 40), ex); cands = None
        if cands is not None:
            done["clean"] = day; _auto_save(c); res = []
        for x in (cands or []):
            try:
                r = term_sell(TermSell(symbol=x["symbol"], qty=x["qty"], confirm=f"SELL {x['qty']} {x['symbol']}"))
                res.append(f"{x['symbol']} {x['qty']} ({x['why']}) {'sent' if r.get('sent') else 'dry run'}")
                J_ = journal(); e_ = J_.get(x["symbol"])
                if r.get("sent") and e_ is not None:
                    e_["exit_why"] = "auto clean-up: " + x["why"]; J_[x["symbol"]] = e_; save_journal(J_)
            except HTTPException as ex:
                res.append(f"{x['symbol']} not sent ({ex.detail})")
            except Exception as ex:  # noqa: BLE001
                res.append(f"{x['symbol']} error ({angel_msg(ex)})")
            time.sleep(0.5)
        log("auto_clean", results=res if cands is not None else "retrying")
        if cands is not None and res:
            alert("auto", "AUTO CLEAN", "Sold holdings no live system manages: " + "; ".join(res), key=f"autoclean:{day}")
    if c["stock_sell"] and (9, 16) <= hm <= (9, 40) and done.get("sell") != day:
        try:                    # 19 Dec 2026 (audit): marked done only after the account / plan were read - an Angel error is retried
            S = sized(account_cached(30)); J = journal()     # every minute until 09:40, then you are told (it used to skip silently)
        except Exception as ex:  # noqa: BLE001
            _auto_retry_or_give_up(c, "sell", day, hm, (9, 40), ex); return
        done["sell"] = day; _auto_save(c); res = []
        for e in S.get("exits") or []:
            if e.get("qty", 0) <= 0:
                continue
            if e.get("outside"):                                     # 3 Dec 2026: exit already fired outside the systems - your tap only
                continue
            if not (J.get(e["symbol"]) or {}).get("system"):       # only stocks the app bought or you handed to a system (Adopt)
                res.append(f"{e['symbol']} left for you (not bought by a system)"); continue
            if skipped("sell", e["symbol"], S.get("asof")):          # 6 Dec 2026: you chose to hold it this session
                res.append(f"{e['symbol']} held - you skipped this sell"); continue
            try:
                r = order(Order(id=e["id"], qty=e["qty"], confirm=f"SELL {e['qty']} {e['symbol']}"), True)
                res.append(f"{e['symbol']} {e['qty']} {'sent' if r.get('sent') else 'dry run'}")
            except HTTPException as ex:
                res.append(f"{e['symbol']} not sent ({ex.detail})")
            except Exception as ex:  # noqa: BLE001
                res.append(f"{e['symbol']} error ({angel_msg(ex)})")
            time.sleep(0.5)
        log("auto_sell", results=res)
        if res:
            alert("auto", "AUTO SELL", "Automatic system sells: " + "; ".join(res), key=f"autosell:{day}")
    if c["stock_buy"] and (9, 20) <= hm <= BUY_UNTIL and done.get("buy") != day:
        M = morning_state()
        if not M.get("done") and hm < (9, 30):
            return                                          # wait for the 09:09 morning check (industry open) a little longer
        # 7 Dec 2026 (Amritpal: "If cash gets released app should proceed with baskets and etfs and mutual funds"): when the cash half
        # is short, wait (margin re-checked every few minutes) instead of giving up for the day: clean-up sales or a deposit release
        # the buys up to BUY_UNTIL. At-open limits placed late still go through order()'s live check (refused if the price has run).
        blk = margin_block("cash_block")
        if blk:
            if done.get("buy_wait") != day:
                done["buy_wait"] = day; _auto_save(c)
                alert("auto", "AUTO BUY", f"Buys waiting for cash: {blk}. They go in as soon as the cash half is covered (clean-up sales "
                      f"or a deposit), until {BUY_UNTIL[0]:02d}:{BUY_UNTIL[1]:02d} IST.", key=f"autobuywait:{day}")
            if hm >= BUY_UNTIL:
                done["buy"] = day; _auto_save(c)
                alert("auto", "AUTO BUY", f"No automatic buys today: {blk}.", key=f"autobuy:{day}")
            return
        try:                    # 19 Dec 2026 (audit): read first, mark done after
            S = sized(account_cached(30)); buys, held_back = auto_buy_list(S)
        except Exception as ex:  # noqa: BLE001
            _auto_retry_or_give_up(c, "buy", day, hm, BUY_UNTIL, ex); return
        done["buy"] = day; _auto_save(c)
        if done.get("buy_wait") == day:
            mf = []
            try:
                mf = [r.get("name") or r.get("symbol") for r in (_etf_json().get("rows") or []) if r.get("kind") == "fund" and (r.get("market") or "IN") == "IN"
                      and (r.get("ath") or {}).get("status") in ("breakout", "open") and not r.get("inverse")][:5]
            except Exception:  # noqa: BLE001
                pass
            alert("auto", "AUTO BUY", "Cash half covered - placing today's buys now." + (f" Mutual funds to buy in your MF app: {', '.join(x for x in mf if x)}." if mf else ""),
                  key=f"autobuygo:{day}")
        res = []
        res += [f"{x['symbol']} skipped ({x['why']})" for x in held_back if x.get("cash_reserve")]
        cash = float(S.get("cash") or 0)
        for r_ in buys:
            v = float(r_.get("value") or 0)
            try:
                o = order(Order(id=r_["id"], qty=r_["qty"], confirm=f"BUY {r_['qty']} {r_['symbol']}"), True)
                cash -= v; res.append(f"{r_['symbol']} {r_['qty']} ({r_.get('system')}) {'sent' if o.get('sent') else 'dry run'}")
                if o.get("sent"):
                    _mark_auto(lambda k, e, s=r_["symbol"]: k == s)
            except HTTPException as ex:
                res.append(f"{r_['symbol']} not sent ({ex.detail})")
            except Exception as ex:  # noqa: BLE001
                res.append(f"{r_['symbol']} error ({angel_msg(ex)})")
            time.sleep(0.5)
        log("auto_buy", results=res)
        alert("auto", "AUTO BUY", ("Automatic system buys: " + "; ".join(res)) if res else "Automatic buys: nothing to buy today.", key=f"autobuy:{day}")


AUTO_SKIP = os.path.join(DATA, "auto_skip.json")


def auto_skip() -> dict:
    """6 Dec 2026 (Amritpal: chart + skip for buys, sells and baskets in Auto): {"buy" / "sell" / "basket": {key: plan date}}. A skip
    holds only for the plan it was made on - a new plan (next session's scan) brings the stock back."""
    try:
        return json.load(open(AUTO_SKIP))
    except Exception:  # noqa: BLE001
        return {}


def skipped(kind, key, asof) -> bool:
    return bool(asof) and (auto_skip().get(kind) or {}).get(key) == asof


class AutoSkip(BaseModel):
    kind: str
    key: str
    asof: str = ""
    skip: bool = True


@app.post("/api/auto/skip")
def auto_skip_set(body: AutoSkip, _=Depends(auth)):
    if body.kind not in ("buy", "sell", "basket"):
        raise HTTPException(400, "kind must be buy, sell or basket")
    d = auto_skip(); m = d.setdefault(body.kind, {})
    if body.skip:
        m[body.key] = body.asof
    else:
        m.pop(body.key, None)
    os.makedirs(DATA, exist_ok=True); json.dump(d, open(AUTO_SKIP, "w")); log("auto_skip", what=body.kind, key=body.key, skip=body.skip)
    return dict(skip=d)


def _late(r_):
    """6 Dec 2026 (Amritpal: "you need show late in this list and I will wait for a pullback"): signal day and how far the price is from
    the system's entry. Buy-stops still under the trigger -> gap to go (negative); limits / triggered -> % past the original entry."""
    ref = r_.get("ref"); trig = r_.get("trigger"); e0 = r_.get("entry0")
    sig = r_.get("signal_date") or r_.get("signal")
    if not sig:
        m = re.search(r"(\d{4}-\d{2}-\d{2})", str(r_.get("id") or ""))
        sig = m.group(1) if m else None
    out = dict(id=r_.get("id"), kind=r_.get("kind"), signal=sig, ref=ref, trigger=trig)
    try:
        if r_.get("kind") in STOP_KINDS and trig and ref:
            out["late"] = round((float(ref) / float(trig) - 1) * 100, 1)          # < 0: still under the trigger (needs to rise)
            out["waits"] = float(ref) < float(trig)
        elif r_.get("late_pct") is not None:
            out["late"] = round(float(r_["late_pct"]), 1)
        elif e0 and ref:
            out["late"] = round((float(ref) / float(e0) - 1) * 100, 1)
        else:
            out["late"] = 0.0
    except Exception:  # noqa: BLE001
        pass
    return out


def auto_buy_list(S):
    """6 Dec 2026: the exact rows the morning auto-buyer sends (same filters, rank order, cash reserve), and the ones it holds back
    with the reason - used by auto_trade and by the 'Next session' preview so the two can never disagree."""
    cash = float(S.get("cash") or 0); keep = AUTO_RESERVE * float(S.get("real_value") or 0); buys, back, seen = [], [], set()
    for r_ in S.get("rows") or []:
        why = r_.get("skip") or ("size 0" if r_.get("qty", 0) <= 0 else "") or ("would use cash / a slot ranked trades need" if r_.get("reserve") else "") \
            or ("outside the systems - your tap" if r_.get("outside") else "") or ("your own pick - GTT only" if r_.get("kind") == "MY_GTT" else "") \
            or ("in ASM / GSM surveillance" if r_.get("surv") else "") or ("already in today's list" if r_["symbol"] in seen else "") \
            or ("skipped by you for this session" if skipped("buy", r_["symbol"], S.get("asof")) else "")
        if why:
            back.append(dict(symbol=r_["symbol"], system=r_.get("system"), why=why, price=r_.get("trigger") or r_.get("price"), stop=r_.get("stop"),
                             skipped=why.startswith("skipped by you"), qty_full=r_.get("qty_full"), value_full=r_.get("value_full"), risk_full=r_.get("risk_full"),
                             cash_short=("cash" in why or "would use cash" in why), **_late(r_))); continue
        v = float(r_.get("value") or 0)
        if cash - v < keep:
            back.append(dict(symbol=r_["symbol"], system=r_.get("system"), why=f"keeps the {AUTO_RESERVE * 100:.0f}% cash reserve", cash_reserve=True,
                             price=r_.get("trigger") or r_.get("price"), stop=r_.get("stop"), qty_full=r_.get("qty_full"), value_full=r_.get("value_full"),
                             risk_full=r_.get("risk_full"), cash_short=True, **_late(r_))); continue
        cash -= v; seen.add(r_["symbol"]); buys.append(r_)
    return buys, back


@app.get("/api/auto/preview")
def auto_preview(_=Depends(auth)):
    """6 Dec 2026 (Amritpal: "Can I see on one screen what trades will be done?"): what Auto will do at the next session, from the same
    functions the morning run uses - clean-up sells, system sells, system buys (and what is held back, with why), Top Bottom levels."""
    c = auto_cfg(); out = dict(on={k: bool(c.get(k)) for k in ("stock_clean", "stock_sell", "stock_buy")}, mode="LIVE" if is_live() else "DRY RUN")
    acc = account_cached(120); S = sized(acc); J = journal()
    out["cash"] = S.get("cash"); out["slots"] = S.get("slots"); out["picks"] = S.get("picks"); out["swing_slots"] = (S.get("swing") or {}).get("slots")
    out["asof"] = S.get("asof")
    try:
        out["clean"] = [dict(symbol=x["symbol"], qty=x["qty"], why=x.get("why"), value=x.get("value"), ltp=x.get("ltp"), avg=x.get("avg")) for x in clean_candidates()] if c.get("stock_clean") else []
        out["clean_kept"] = [dict(symbol=x["symbol"], qty=x["qty"], why=x.get("why"), value=x.get("value"), ltp=x.get("ltp"), avg=x.get("avg"), kept=x.get("kept")) for x in clean_candidates(kept=True)]
    except Exception as ex:  # noqa: BLE001
        out["clean"] = []; out["clean_err"] = str(ex)[:120]
    sells = []
    for e in S.get("exits") or []:
        if e.get("qty", 0) <= 0:
            continue
        if e.get("outside") or not (J.get(e["symbol"]) or {}).get("system"):
            sells.append(dict(symbol=e["symbol"], qty=e["qty"], system=e.get("system"), why=e.get("why"), auto=False)); continue
        sk = skipped("sell", e["symbol"], S.get("asof"))
        sells.append(dict(symbol=e["symbol"], qty=e["qty"], system=e.get("system"), why=e.get("why"), auto=bool(c.get("stock_sell")) and not sk, skipped=sk))
    out["sells"] = sells
    blk = margin_block("cash_block"); out["buy_block"] = blk or ""
    buys, back = auto_buy_list(S)
    out["buys"] = [dict(symbol=r["symbol"], system=r.get("system"), qty=r.get("qty"), price=r.get("trigger") or r.get("price"), value=r.get("value"),
                        stop=r.get("stop"), order=r.get("order"), risk=r.get("risk_amt"), **_late(r)) for r in buys] if c.get("stock_buy") and not blk else []
    out["held_back"] = back + ([dict(symbol=r["symbol"], system=r.get("system"), why=blk, price=r.get("trigger") or r.get("price"), stop=r.get("stop"),
                                     qty_full=r.get("qty_full"), value_full=r.get("value_full"), risk_full=r.get("risk_full"), cash_short=True, **_late(r))
                                for r in buys] if blk and c.get("stock_buy") else [])
    # 6 Dec 2026 (Amritpal: "even if you are limiting due to cash issue, show me stock buys in auto, i may trade on mtf"): the buys that only
    # cash stops, at their full system size (risk / stop, max 10% a stock) - for your own order (MTF); the app does not place them
    AL_ = alloc()
    out["mtf"] = [x for x in out["held_back"] if x.get("cash_short") and (x.get("qty_full") or 0) > 0
                  and float(AL_.get(SYS_BUCKET.get(x.get("system") or "", "mom"), 0) or 0) > 0]      # only systems you have switched on
    out["held"] = sorted(k for k, v in (S.get("held") or {}).items() if v)
    fo = []
    for inst in TB_DIRS:
        if inst in TB_RETIRED or not os.path.isdir(TB_DIRS[inst]):
            continue
        try:
            P = _tbr("pending.json", {}, inst); A = _tbr("answers.json", {}, inst); st = _tbr("status.json", {}, inst) or {}
            lv = [dict(key=k, text=(v.get("text") if isinstance(v, dict) else str(v))[:200], ok=(A.get(k) if isinstance(A, dict) else None))
                  for k, v in (P.items() if isinstance(P, dict) else [])]
            fo.append(dict(inst=inst, name=TB_NAME.get(inst, inst), live=tb_live(inst), auto=tb_auto(inst), pos=st.get("pos") or st.get("position"), levels=lv[:4]))
        except Exception:  # noqa: BLE001
            pass
    out["fo"] = fo
    # 6 Dec 2026 (Amritpal: "what is to be bought should be visible under Auto different bot tabs"): baskets the 09:20 run would push
    try:
        d5 = _b5_cfg(); a5 = (d5.get("NSE") or {}).get("A") or {}
        out["baskets_on"] = bool(a5.get("on")); out["baskets"] = []
        BJ = basket_json(); out["baskets_asof"] = BJ.get("asof")
        for r in BJ.get("rows") or []:
            if r.get("state") == "live" and r.get("buy_now"):
                auto_ok = r.get("variant") in B5_AUTO_VARIANTS
                why = "" if auto_ok else "manual Buy only (this basket type is not in the automatic list)"
                if auto_ok and r["id"] in (a5.get("pushed") or {}):
                    why = "already on Angel"
                if auto_ok and not why:
                    hit, names = _basket_overlap(r)
                    if len(hit) >= BASKET_OVERLAP:
                        why = f"same stocks as the open basket {' / '.join(names)} ({len(hit)} of 5 already held for it)"
                if auto_ok and not why and skipped("basket", r["id"], BJ.get("asof")):
                    why = "skipped by you for this session"
                out["baskets"].append(dict(id=r["id"], skipped=why.startswith("skipped"), name=r.get("group"), system=r.get("system"), members=r.get("members") or [], stop=r.get("stop"),
                                           risk_pct=r.get("risk_pct"), auto=auto_ok and not why, why=why))
    except Exception as ex:  # noqa: BLE001
        out["baskets"] = []; out["baskets_err"] = str(ex)[:120]
    return out


def _mark_auto(match):
    """4 Dec 2026: journal entries placed by the automatic system (not by hand) carry auto=True - Auto › Bot trades lists only these."""
    try:
        J = journal(); n = 0
        for k, e in J.items():
            if not k.startswith("_") and isinstance(e, dict) and match(k, e):
                e["auto"] = True; n += 1
        if n:
            save_journal(J)
    except Exception as ex:  # noqa: BLE001
        log("mark_auto_error", error=str(ex)[:120])


def _auto_logged():
    """symbols the automatic stock buyer sent (orders.jsonl 'auto_buy' lines) - for journal entries made before the auto flag existed."""
    out = set()
    try:
        for line in open(os.path.join(DATA, "orders.jsonl")):
            if '"auto_buy"' not in line:
                continue
            for r in (json.loads(line).get("results") or []):
                r = str(r)
                if r.endswith(" sent"):
                    out.add(r.split(" ")[0])
    except Exception:  # noqa: BLE001
        pass
    return out


# 6 Dec 2026 (Amritpal: "put other baskets in auto too"): the "most traded 5" baskets (theme-5lead / ind-5lead) join the automatic list.
# Test (claude/small-industry-theme-baskets-test.md): industry most-traded +17.9%/yr 2019+ (like the strongest); theme most-traded weaker
# (+0-2% 2010-18, +6-12% 2019+).
B5_AUTO_VARIANTS = ("theme-5str", "ind-5str", "x-theme", "x-ind", "theme-5lead", "ind-5lead")


def basket_auto():
    """3 Dec 2026 (Amritpal: "when I put Auto ON it should do automatically as and when comes"): with the India basket switch ON
    (password + AUTO) and Live orders on, every weekday 09:20-09:45 IST each new 'Buy now' basket from the nightly scan goes on Angel
    as GTT buys (same path and checks as the Push button), once per basket. MANUAL NOW switches it off."""
    t = ist_now(); hm = (t.hour, t.minute)
    if t.weekday() >= 5 or not ((9, 20) <= hm <= BUY_UNTIL):
        return
    d = _b5_cfg(); a = (d.get("NSE") or {}).get("A") or {}; day = t.date().isoformat()
    if not a.get("on") or not a.get("capital") or a.get("done") == day or not is_live():
        return
    p = os.path.join(DATA, "basket5.json")

    def _save(a_):
        d.setdefault("NSE", {})["A"] = a_; tmp = p + ".tmp"; json.dump(d, open(tmp, "w")); os.replace(tmp, p)
    blk = margin_block("cash_block")
    if blk:                     # 7 Dec 2026: wait for cash (clean-up sales / a deposit) until BUY_UNTIL instead of giving up
        if a.get("wait") != day:
            a["wait"] = day; _save(a)
            alert("auto", "AUTO BASKETS", f"Baskets waiting for cash: {blk}. They go in once the cash half is covered, until "
                  f"{BUY_UNTIL[0]:02d}:{BUY_UNTIL[1]:02d} IST.", key=f"autobkwait:{day}")
        if hm >= BUY_UNTIL:
            a["done"] = day; _save(a)
            alert("auto", "AUTO BASKETS", f"No automatic baskets today: {blk}.", key=f"autobk:{day}")
        return
    try:                        # 19 Dec 2026 (audit): read the scan first, mark done after - a failed read is retried every minute
        BJ = basket_json()
        rows = [r for r in BJ.get("rows") or [] if r.get("state") == "live" and r.get("buy_now") and r.get("variant") in B5_AUTO_VARIANTS
                and r["id"] not in (a.get("pushed") or {}) and not skipped("basket", r["id"], BJ.get("asof"))]
    except Exception as ex:  # noqa: BLE001
        log("basket_auto_error", error=str(ex)[:200])
        if hm >= BUY_UNTIL:
            a["done"] = day; _save(a)
            alert("auto", "AUTO BASKETS", f"No automatic baskets today: the basket scan could not be read ({str(ex)[:80]}).", key=f"autobkfail:{day}")
        return
    a["done"] = day; _save(a)
    res = []
    for r in rows:
        try:
            pv = basket5_preview(BasketPush(id=r["id"], capital=float(a["capital"]), risk=float(a.get("risk") or 1)), True)
            o = basket5_push(BasketPush(id=r["id"], capital=float(a["capital"]), risk=float(a.get("risk") or 1), confirm=pv["confirm"]), True)
            _mark_auto(lambda k, e, bid=r["id"]: e.get("basket") == bid)
            res.append(f"{r['group']}: {o.get('msg', '')[:60]}")
        except HTTPException as ex:
            res.append(f"{r['group']} not sent ({ex.detail})")
        except Exception as ex:  # noqa: BLE001
            res.append(f"{r['group']} error ({angel_msg(ex)})")
        time.sleep(0.5)
    log("basket_auto", results=res)
    if res:
        alert("auto", "AUTO BASKETS", "Automatic baskets: " + "; ".join(res), key=f"autobk:{day}")


# ------------------------------------------------------------------ Top Bottom on moomoo (24 Nov 2026), tools/live_server/mm_tb.py
TB_WORLD_URL = ENV.get("TB_WORLD_URL", "https://raw.githubusercontent.com/drsinghap81/blank-app/main/data/scan/tb_world.json")
_tbw_cache = dict(t=0, d=None); _mmtb = {}


def tb_world():
    if ENV.get("TB_WORLD_FILE"):
        return json.load(open(ENV["TB_WORLD_FILE"]))
    if _tbw_cache["d"] is None or time.time() - _tbw_cache["t"] > 600:
        r = requests.get(TB_WORLD_URL, params=dict(t=int(time.time())), timeout=30); r.raise_for_status(); _tbw_cache.update(t=time.time(), d=r.json())
    return _tbw_cache["d"]


def mmtb_job():
    if "j" not in _mmtb:
        import mm_tb
        _mmtb["j"] = mm_tb.MMTB(moomoo, DATA, tb_world, log=lambda ev, **kw: log(ev, **kw),
                                alert=lambda text, key=None: alert("mm_tb", "MOOMOO", text, key=key, mk="US"),
                                auto_on=lambda mk: bool(auto_cfg().get("mm_us" if mk == "US" else "mm_au")), live_on=is_live)
    return _mmtb["j"]


_mmplan = {}


def _plan_quote(sym, mk):
    if mk == "US":
        return float(moomoo.snapshot([sym], mk="US")[sym]["last"])
    return yq(sym, "ASX").get("ltp")


def _plan_candles(sym, mk):
    y = sym.replace(".", "-") + (".AX" if mk == "ASX" else "")
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{y}", params=dict(interval="1d", range="2y"),
                     headers={"User-Agent": "Mozilla/5.0 (Trend Desk personal app)"}, timeout=20)
    r.raise_for_status(); res = r.json()["chart"]["result"][0]
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(MKT_TZ[mk][0])
    return [(datetime.fromtimestamp(t, tz).date().isoformat(), c) for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]) if c]


def mmplan_job():
    """30 Nov 2026 (Amritpal: "I need gtt same way ... as angel"): US / ASX plan orders on moomoo with the Angel rules - tools/live_server/mm_plan.py"""
    if "j" not in _mmplan:
        import mm_plan
        _mmplan["j"] = mm_plan.PlanOrders(moomoo, DATA, mkt_plan, _plan_quote, log=lambda ev, **kw: log(ev, **kw),
                                          alert=lambda text, key=None: alert("mm_plan", "MOOMOO", text, key=key, mk="US"),
                                          live_on=is_live, chase=CHASE, net=TRAIL_GAP, max_value=MM_MAX_ORDER_VALUE,
                                          candles=_plan_candles,
                                          etfs=lambda mk, ex: etf_rows(exits=ex, mkt="US" if mk == "US" else "AU"))
    return _mmplan["j"]


class PlanOrderW(BaseModel):
    market: str
    id: str
    qty: int
    confirm: str = ""


@app.post("/api/world/order")
def world_order(body: PlanOrderW, _=Depends(auth)):
    _mm_ready()
    import mm_plan
    try:
        return mmplan_job().order(body.market.upper(), body.id, body.qty, body.confirm)
    except mm_plan.Refused as ex:
        raise HTTPException(400, str(ex))


@app.get("/api/world/book")
def world_book(_=Depends(auth)):
    return mmplan_job().status(skipped=lambda mk, sym, asof: skipped("buy", f"{mk}:{sym}", asof))


class WorldAdopt(BaseModel):
    market: str
    symbol: str
    confirm: str = ""


@app.post("/api/world/adopt")
def world_adopt(body: WorldAdopt, _=Depends(auth)):
    """7 Dec 2026 (Amritpal: "Option to adopt to system for syi and aqlt"): a moomoo ETF (in an open ETF ATH trade on the scan) or a stock
    (in today's plan) you hold joins the app's book: protective GTC stop, daily raise, sold on the system's exit."""
    _mm_ready()
    import mm_plan
    mk = body.market.upper(); sym = body.symbol.upper().replace(".AX", "")
    if mk not in ("US", "ASX"):
        raise HTTPException(400, "market must be US or ASX")
    hit = _world_hit(mk, sym)
    if not hit:
        raise HTTPException(400, f"{sym} is not in an open ETF ATH trade or in today's US/ASX plan - nothing to adopt it into")
    try:
        return mmplan_job().adopt(mk, sym, hit[0], hit[1], hit[2], body.confirm)
    except mm_plan.Refused as ex:
        raise HTTPException(400, str(ex))


def _world_hit(mk, sym):
    """(system, stop, kind) a moomoo holding can be adopted into, or None."""
    mkt = "US" if mk == "US" else "AU"; hit = None
    for x in _etf_json().get("rows") or []:
        if x.get("kind") == "etf" and (x.get("market") or "IN") == mkt and str(x.get("symbol") or "").upper().replace(".AX", "") == sym:
            a = x.get("ath") or {}
            if a.get("status") in ("open", "breakout") and a.get("sma30"):
                hit = ("ETF ATH", float(a["sma30"]), "ATH_BRK")
            break
    if not hit:
        P = mkt_plan(mk) or {}
        for r in [*(P.get("top") or []), *(P.get("swing") or []), *(P.get("more") or [])]:
            if str(r.get("symbol", "")).upper().replace(".AX", "") == sym and r.get("stop") and r.get("system") in ("Monthly ATH", "Trend 9/21"):
                hit = (r["system"], float(r["stop"]), r.get("kind") or "ATH_BRK"); break
    return hit


@app.get("/api/world/holdings")
def world_holdings(_=Depends(auth)):
    """13 Dec 2026 (Amritpal: "How to adopt, sell whatever is not in system" -> "Not on this" on the Auto ASX group): every moomoo
    holding per market with what the app does with it - managed (in the book), adoptable (system + stop) or no system (yours to sell)."""
    _mm_ready()
    import mm_plan
    j = mmplan_job(); out = {}
    for mk in ("US", "ASX"):
        try:
            pos = j.mm.positions(mm_plan.MMK[mk])
        except Exception as ex:
            out[mk] = dict(error=str(ex)[:160]); continue
        B = j.st.get(mk) or {}; rows = []
        for p in pos:
            if p["qty"] <= 0:
                continue
            sym = p["sym"]; b = B.get(sym) if isinstance(B.get(sym), dict) else None
            r = dict(symbol=sym, qty=p["qty"], cost=p.get("cost"), price=p.get("price"), pnl=p.get("pnl"))
            if b and b.get("state") in ("open", "pending", "exiting"):
                r.update(managed=b.get("system"), stop=b.get("stop_px") or b.get("stop"))
            else:
                h = _world_hit(mk, sym)
                if h:
                    r.update(adopt=h[0], stop=h[1])
            rows.append(r)
        out[mk] = dict(rows=rows)
    return dict(env=getattr(moomoo, "env_name", None), markets=out)


class TidyItem(BaseModel):
    market: str
    symbol: str
    act: str


class Tidy(BaseModel):
    items: list[TidyItem]
    confirm: str = ""


@app.post("/api/world/tidy")
def world_tidy(body: Tidy, _=Depends(auth)):
    """13 Dec 2026 (Amritpal: "make all this process very user friendly" -> app sells on my tap, one confirm for everything): the moomoo
    holdings screen sends every choice at once - adopt (into the system the scan gives) or sell (whole holding, limit near the price).
    One confirmation "DO <n>" for the lot; each item reports its own result."""
    _mm_ready()
    import mm_plan
    items = [i for i in body.items if i.act in ("adopt", "sell")]
    if not items:
        raise HTTPException(400, "nothing chosen")
    if body.confirm.strip().upper() != f"DO {len(items)}":
        raise HTTPException(400, f'type DO {len(items)} to confirm')
    j = mmplan_job(); out = []
    for i in items:
        mk = i.market.upper(); sym = i.symbol.upper().replace(".AX", "")
        try:
            if mk not in ("US", "ASX"):
                raise mm_plan.Refused("market must be US or ASX")
            if i.act == "adopt":
                h = _world_hit(mk, sym)
                if not h:
                    raise mm_plan.Refused("no system to adopt it into today")
                r = j.adopt(mk, sym, h[0], h[1], h[2], f"ADOPT {sym}")
            else:
                r = j.sell_holding(mk, sym)
            out.append(dict(symbol=sym, market=mk, act=i.act, ok=True, msg=r.get("msg")))   # noqa: E501
        except mm_plan.Refused as ex:
            out.append(dict(symbol=sym, market=mk, act=i.act, ok=False, msg=str(ex)))
        except Exception as ex:  # noqa: BLE001
            out.append(dict(symbol=sym, market=mk, act=i.act, ok=False, msg=str(ex)[:160]))
    log("world_tidy", done=[f"{x['act']} {x['market']}:{x['symbol']} {'ok' if x['ok'] else 'refused: ' + str(x.get('msg') or '')[:80]}" for x in out])
    return dict(ok=all(x["ok"] for x in out), results=out)


class WorldCfg(BaseModel):
    market: str
    capital: float | None = None
    risk_pct: float | None = None
    max_pos: int | None = None


@app.post("/api/world/cfg")
def world_cfg(body: WorldCfg, _=Depends(auth)):
    """6 Dec 2026: capital / risk / max positions for the automatic US / ASX stock systems on moomoo."""
    mk = body.market.upper()
    if mk not in ("US", "ASX"):
        raise HTTPException(400, "market must be US or ASX")
    return mmplan_job().set_cfg(mk, capital=body.capital, risk_pct=body.risk_pct, max_pos=body.max_pos)


_USOPT = {}


def usopt_job():
    """16 Dec 2026: SPY option 5-minute candle log (us_optlog.py) - read-only, for the option-trader-on-S&P backtest."""
    if "j" not in _USOPT:
        import us_optlog
        _USOPT["j"] = us_optlog.OptLog(lambda: moomoo._q(), DATA, log=log)
    return _USOPT["j"]


@app.get("/api/us/optlog")
def us_optlog_get(_=Depends(auth)):
    return usopt_job().status()


@app.get("/api/mmtb")
def mmtb_get(_=Depends(auth)):
    return mmtb_job().status()


class MMTBCfg(BaseModel):
    market: str
    capital: float | None = None
    risk_pct: float | None = None


class MMEnv(BaseModel):
    env: str
    password: str = ""
    confirm: str = ""


@app.post("/api/mm/env")
def mm_env(body: MMEnv, request: Request, _=Depends(auth)):
    """25 Nov 2026 (Amritpal: "I thought you already have this in app"): moomoo paper <-> real from the app. REAL needs the app password,
    the word REAL typed, and MOOMOO_TRADE_PWD already in the server's .env (typed there by the user - never through the app); the
    unlock is tested before switching. Either way is refused while the server has moomoo trades or orders open (Top Bottom or RSI(2)),
    so paper positions are never managed on the real account or the other way round. Stored in var/mm_env.json."""
    want = "REAL" if body.env.strip().upper() == "REAL" else "SIMULATE"
    if want == moomoo.env_name:
        return dict(ok=True, env=want, msg="already on the " + ("real" if want == "REAL" else "paper") + " account")
    J = mmtb_job(); busy = [f"{mk} {s} ({p.get('state')})" for mk, P in J.st["pos"].items() for s, p in P.items() if p.get("state") in ("open", "pending", "watch")]
    busy += [f"US {s} (RSI2)" for s in (us_journal().get("pos") or {})]
    if busy:
        raise HTTPException(409, "close these first, they belong to the " + ("paper" if moomoo.env_name == "SIMULATE" else "real") + " account: " + ", ".join(busy[:8]))
    if want == "REAL":
        if not ALLOW_APP_LIVE:
            raise HTTPException(403, "switching to real from the app is turned off on the server (ALLOW_APP_LIVE=0)")
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "REAL":
            raise HTTPException(400, "type REAL to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); log("mm_env_fail", ip=ip)
            raise HTTPException(401, "wrong password")
        FAILS.pop(ip, None)
        if not getattr(moomoo, "pwd", "x"):
            raise HTTPException(400, "first type your moomoo TRADING password into the server's .env (MOOMOO_TRADE_PWD=...) and restart - it never goes through the app")
        old = moomoo.env_name; moomoo.env_name = "REAL"
        try:
            if hasattr(moomoo, "_t"):
                m, t, _e = moomoo._t("US"); t.close()        # unlock test
        except Exception as ex:  # noqa: BLE001
            moomoo.env_name = old
            raise HTTPException(400, f"moomoo would not unlock the real account: {str(ex)[:160]}")
    else:
        moomoo.env_name = "SIMULATE"
    with J.lock:
        J.st["unsupported"] = {}; J._save()                   # order types refused on one account may work on the other
    os.makedirs(DATA, exist_ok=True)
    json.dump(dict(env=moomoo.env_name, at=time.time()), open(os.path.join(DATA, "mm_env.json"), "w"))
    log("mm_env", env=moomoo.env_name)
    return dict(ok=True, env=moomoo.env_name, msg="moomoo now on the " + ("REAL money" if moomoo.env_name == "REAL" else "paper") + " account")


@app.post("/api/mmtb/cfg")
def mmtb_cfg(body: MMTBCfg, _=Depends(auth)):
    if body.market not in ("US", "AU"):
        raise HTTPException(400, "market must be US or AU")
    return mmtb_job().set_cfg(body.market, capital=body.capital, risk_pct=body.risk_pct)


# ------------------------------------------------------------------ moomoo order ticket (24 Nov 2026)
# Amritpal: "provide me provision to send orders like we have for Angel, that way we can check live". Any US / ASX symbol, BUY or SELL,
# LIMIT (or MARKET), typed confirmation "BUY 3 QQQ", only with Live orders on, value capped (MM_MAX_ORDER_VALUE, local currency),
# SELL only up to what you hold (no short selling). Goes to the account set on the server: SIMULATE (paper) unless MOOMOO_ENV=REAL.
MM_MAX_ORDER_VALUE = float(ENV.get("MM_MAX_ORDER_VALUE", "25000"))


class MMOrder(BaseModel):
    market: str
    symbol: str
    side: str
    qty: float
    price: float = 0.0
    kind: str = "LIMIT"          # LIMIT | MARKET | STOP_LIMIT (buy-stop: trigger = the breakout level, price = the limit)
    trigger: float = 0.0
    confirm: str = ""


def _mm_ready():
    if not (getattr(moomoo, "enabled", False) and getattr(moomoo, "trade_on", False)):
        raise HTTPException(400, "moomoo trading is off on the server (connect moomoo first)")


@app.get("/api/mm/book")
def mm_book(market: str = "US", _=Depends(auth)):
    _mm_ready()
    if market not in ("US", "AU"):
        raise HTTPException(400, "market must be US or AU")
    out = dict(market=market, env=moomoo.env_name, live=is_live(), max_value=MM_MAX_ORDER_VALUE)
    for k, fn in (("orders", moomoo.orders_today), ("positions", moomoo.positions)):
        try:
            out[k] = fn(market)
        except Exception as ex:  # noqa: BLE001
            out[k] = []; out[k + "_error"] = str(ex)[:200]
    try:
        out["cash"] = moomoo.cash(market)
    except Exception as ex:  # noqa: BLE001
        out["cash_error"] = str(ex)[:200]
    return out


@app.post("/api/mm/order")
def mm_order(body: MMOrder, _=Depends(auth)):
    _mm_ready()
    mk = body.market.upper(); side = body.side.upper(); sym = body.symbol.strip().upper().replace(".AX", "")
    if mk not in ("US", "AU") or side not in ("BUY", "SELL") or body.kind not in ("LIMIT", "MARKET", "STOP_LIMIT"):
        raise HTTPException(400, "check market (US/AU), side (BUY/SELL) and order type (LIMIT/MARKET/STOP_LIMIT)")
    if body.kind == "STOP_LIMIT" and not (body.trigger > 0 and body.price > 0 and (body.price >= body.trigger if side == "BUY" else body.price <= body.trigger)):
        raise HTTPException(400, "a stop-limit needs a trigger and a limit (buy: limit at or above the trigger)")
    if not sym or len(sym) > 12 or not all(ch.isalnum() or ch in ".-" for ch in sym):
        raise HTTPException(400, "check the symbol")
    if body.qty <= 0 or body.qty != int(body.qty):
        raise HTTPException(400, "quantity must be a whole number of shares")
    q = int(body.qty)
    if body.confirm.strip().upper() != f"{side} {q} {sym}":
        raise HTTPException(400, f'type "{side} {q} {sym}" to confirm')
    if not is_live():
        raise HTTPException(400, "Live orders is off (Settings): switch it on to send to moomoo")
    px = body.price
    if body.kind == "MARKET" or px <= 0:
        try:
            px = float(moomoo.snapshot([sym], mk=mk)[sym]["last"])
        except Exception as ex:  # noqa: BLE001
            if body.kind == "MARKET":
                raise HTTPException(400, f"no price from moomoo for {sym} ({str(ex)[:80]}): send a LIMIT order with your price")
            raise HTTPException(400, "enter a limit price")
    if q * px > MM_MAX_ORDER_VALUE:
        raise HTTPException(400, f"order value {q * px:,.0f} is above the limit {MM_MAX_ORDER_VALUE:,.0f} (MM_MAX_ORDER_VALUE on the server)")
    if side == "SELL":
        try:
            held = sum(p["qty"] for p in moomoo.positions(mk) if p["sym"] == sym)
        except Exception as ex:  # noqa: BLE001
            raise HTTPException(502, f"couldn't read your moomoo positions: {str(ex)[:120]}")
        if q > held:
            raise HTTPException(400, f"you hold {held:g} {sym} on this account - no short selling from the app")
    try:
        oid = moomoo.place(sym, side, q, {"MARKET": "MARKET", "STOP_LIMIT": "STOP_LIMIT"}.get(body.kind, "NORMAL"), round(px, 3),
                           aux=round(body.trigger, 3) if body.kind == "STOP_LIMIT" else None, tif="DAY", mk=mk, remark="trenddesk-manual")
    except Exception as ex:  # noqa: BLE001
        log("mm_order_rejected", market=mk, symbol=sym, side=side, qty=q, error=str(ex)[:200])
        raise HTTPException(400, f"moomoo rejected it: {str(ex)[:200]}")
    log("mm_order", market=mk, symbol=sym, side=side, qty=q, price=px, order_type=body.kind, env=moomoo.env_name, order_id=oid)
    st = {}
    try:
        time.sleep(1.5); st = moomoo.order(oid, mk=mk)
    except Exception:  # noqa: BLE001
        pass
    return dict(ok=True, order_id=oid, env=moomoo.env_name, status=st.get("status"), dealt=st.get("dealt"), avg=st.get("avg"),
                msg=f"Sent to moomoo ({'PAPER' if moomoo.env_name == 'SIMULATE' else 'REAL'}): {side} {q} {sym} {body.kind} {round(px, 3)} - order {oid} {st.get('status') or ''}")


class MMCancel(BaseModel):
    market: str
    order_id: str


@app.post("/api/mm/cancel")
def mm_cancel(body: MMCancel, _=Depends(auth)):
    _mm_ready()
    ok = moomoo.cancel(body.order_id, mk=body.market.upper()); log("mm_cancel", market=body.market, order_id=body.order_id, ok=ok)
    if not ok:
        raise HTTPException(400, "moomoo did not cancel it (already filled or cancelled?)")
    return dict(ok=True)


_RECON = {}


@app.post("/api/gtt_reconcile")
def gtt_reconcile_api(_=Depends(auth)):
    """1 Dec 2026: run the Angel GTT check now (orphan GTT buys, missing stops, holdings with no system)."""
    return gtt_reconcile(force=True)


def gtt_reconcile(force=False):
    """1 Dec 2026 (Amritpal: GRAPHITE was bought at the open by a GTT buy left on Angel after its setup ended; ANGELONE's stop raise
    said "Order not found"): compare Angel's active GTTs with the journal, twice a market day (09:20 and 13:00 IST) or on demand.
      - a BUY GTT the app placed that the journal no longer waits on (cancelled / ended / unknown pending) -> cancel it + alert
      - a BUY GTT the app did not place -> alert once a day (it may be yours: cancel it in Angel if not)
      - a system trade held on Angel whose stop GTT is not active -> place the stop again (the protective-stop path) + alert
      - an Angel holding no system manages -> one alert a day listing them (Adopt gives them a system and a stop)
    Live mode only; read-only on any error."""
    if not is_live():
        return dict(skipped="dry run")
    try:
        G = broker.gtt_list(); acc = broker.account()
    except Exception as ex:  # noqa: BLE001
        log("gtt_reconcile_error", error=str(ex)[:200]); return dict(error=str(ex)[:200])
    J = journal(); today = ist_now().date().isoformat(); out = dict(cancelled=[], unknown_buys=[], restopped=[], no_system=[])
    held = {h["symbol"]: h["qty"] for h in acc["holdings"] if h["qty"] > 0}
    waiting = {str(e.get("gtt_buy_id")) for k, e in J.items() if not k.startswith("_") and e.get("state") == "pending" and e.get("gtt_buy_id")}
    waiting |= {str(e["add"]["gtt_buy_id"]) for k, e in J.items() if not k.startswith("_") and isinstance(e, dict) and e.get("state") == "open"
                and (e.get("add") or {}).get("gtt_buy_id")}
    ours = {str(e.get("gtt_buy_id")) for e in list(J.values()) + list((J.get("_done") or {}).values()) if isinstance(e, dict) and e.get("gtt_buy_id")}
    active_sell = {str(g["id"]) for g in G if str(g.get("side")).upper() == "SELL"}
    for g in G:
        if str(g.get("side")).upper() != "BUY" or str(g["id"]) in waiting:
            continue
        if str(g["id"]) in ours:
            try:
                broker.gtt_cancel(g["id"], g["symbol"]); out["cancelled"].append(g["symbol"])
                log("gtt_orphan_cancel", symbol=g["symbol"], gtt_id=g["id"], trigger=g.get("trigger"))
                alert("exit", g["symbol"], f"Old GTT buy at {g.get('trigger')} was still on Angel after its setup ended - cancelled now.",
                      key=f"gttorphan:{g['id']}")
            except Exception as ex:  # noqa: BLE001
                alert("nostop", g["symbol"], f"An old GTT buy at {g.get('trigger')} is still on Angel and could not be cancelled "
                      f"({str(ex)[:60]}) - cancel it in Angel.", key=f"gttorphanfail:{g['id']}:{today}")
        else:
            out["unknown_buys"].append(g["symbol"])
            alert("info", g["symbol"], f"A GTT buy at {g.get('trigger')} on Angel was not placed by the app. Cancel it in Angel if it "
                  f"is not yours - it would buy outside your systems.", key=f"gttunknown:{g['id']}:{today}")
    changed = False
    for sym, e in J.items():
        if sym.startswith("_") or e.get("state") != "open" or held.get(sym, 0) <= 0 or not e.get("gtt_id"):
            continue
        if str(e["gtt_id"]) not in active_sell:
            old = e.pop("gtt_id"); e["gtt_tries"] = 0; _protect(sym, e); changed = True; out["restopped"].append(sym)
            log("gtt_restop", symbol=sym, old=old, new=e.get("gtt_id"))
            alert("nostop", sym, f"The stop GTT for {sym} was missing on Angel"
                  + (f" - placed again at {e.get('gtt_trigger')}." if e.get("gtt_id") else " and could NOT be placed again - put a stop in Angel now."),
                  key=f"restop:{sym}:{today}")
    if changed:
        save_journal(J)
    tracked = {k for k in J if not k.startswith("_")}
    out["no_system"] = sorted(s_ for s_ in held if s_ not in tracked)
    if out["no_system"]:
        alert("info", "", f"Held on Angel with no system or stop: {', '.join(out['no_system'][:12])}. Trade Live > Not in any system > "
              f"Adopt gives them a system and a stop.", key=f"nosys:{today}")
    log("gtt_reconcile", **{k: v for k, v in out.items()})
    return out


def _auto_loop():
    n = 0
    while True:
        _HB["auto"] = time.time(); n += 1
        try:
            t = ist_now()
            if t.weekday() < 5 and (9, 15) <= (t.hour, t.minute) <= (23, 30):
                try:
                    dd_watch()
                except Exception as ex:  # noqa: BLE001
                    log("dd_watch_error", error=str(ex)[:160])
            if t.weekday() < 5 and (9, 0) <= (t.hour, t.minute) <= (15, 30):
                try:                                # 5-6 Dec 2026: every NSE futures Top Bottom bot reads the F&O room from this file (from 09:00 so it is fresh at the open)
                    r = dict(fo_room(), at=time.time()); json.dump(r, open(FO_ROOM_FILE + ".tmp", "w")); os.replace(FO_ROOM_FILE + ".tmp", FO_ROOM_FILE)
                except Exception as ex:  # noqa: BLE001
                    log("fo_room_file_error", error=str(ex)[:160])
            if t.weekday() < 5 and (9, 15) <= (t.hour, t.minute) <= (15, 30):
                margin_check()
                slot = "am" if (t.hour, t.minute) >= (9, 20) and t.hour < 13 else "pm" if t.hour >= 13 else None
                if slot and _RECON.get(slot) != t.date():
                    _RECON[slot] = t.date()
                    try:
                        gtt_reconcile()
                    except Exception as ex:  # noqa: BLE001
                        log("gtt_reconcile_error", error=str(ex)[:200])
            auto_trade()
            try:
                basket_auto()
            except Exception as ex:  # noqa: BLE001
                log("basket_auto_error", error=str(ex)[:200])
            try:
                auto_adopt()
            except Exception as ex:  # noqa: BLE001
                log("auto_adopt_error", error=str(ex)[:200])
            try:
                if getattr(moomoo, "enabled", False):
                    usopt_job().maybe_run()          # 16 Dec 2026: read-only SPY option candles for the option-trader backtest
            except Exception as ex:  # noqa: BLE001
                log("us_optlog_loop_error", error=str(ex)[:200])
            if n % 2 == 0:
                mmtb_job().step()
                try:
                    mmplan_job().step(auto_on=lambda mk: bool(auto_cfg().get("us_sys" if mk == "US" else "au_sys")),
                                      skipped=lambda mk, sym, asof: skipped("buy", f"{mk}:{sym}", asof),
                                      etf_on=lambda mk: bool(auto_cfg().get("us_etf" if mk == "US" else "au_etf")))
                except Exception as ex:  # noqa: BLE001
                    log("mm_plan_loop_error", error=str(ex)[:200])
        except Exception as ex:  # noqa: BLE001
            log("auto_loop_error", error=str(ex)[:200])
        time.sleep(60)


def _tb_loop():
    """Top Bottom approvals are checked every 5 s (a reversal prompt in market hours can't wait for the 2-minute loop)."""
    while True:
        _HB["tb"] = time.time()
        try:
            tb_watch()
        except Exception as ex:  # noqa: BLE001
            log("tb_watch_error", error=str(ex)[:200])
        time.sleep(5)


# ------------------------------------------------------------------ background: fills + stops every 2 minutes in market hours
# ------------------------------------------------------------------ US RSI(2) dip-buys on moomoo (14 Nov 2026)
# Same rules as tools/moomoo_rsi2 (project note moomoo-rsi2-bot.md): S&P 500, 50-day avg volume > 2M, price > SMA200 and
# RSI(2) < 10 -> buy near the US close; sell near the close when price > SMA5 or after 7 trading days; GTC stop at
# entry - 3 ATR(14) on moomoo. Levels from data/scan/us/rsi2.json (GitHub job after each US close), live prices from OpenD.
# Orders go out only from the app (typed confirmation), only when Live orders is on, and to moomoo's PAPER account unless
# MOOMOO_ENV=REAL in .env. The server only ever sells shares it bought for this system (us_journal.json).
RSI2_URL = ENV.get("RSI2_URL", "https://raw.githubusercontent.com/drsinghap81/blank-app/main/data/scan/us/rsi2.json")
US_CAPITAL = float(ENV.get("US_RSI2_CAPITAL", "10000")); US_SLOTS = int(ENV.get("US_RSI2_SLOTS", "10"))
US_MAX_ORDERS_DAY = int(ENV.get("US_MAX_ORDERS_DAY", "12")); US_LIMIT_BUF = float(ENV.get("US_LIMIT_BUFFER_PCT", "0.5")) / 100
_rsi2 = dict(t=0, d=None)


def et_now():
    return datetime.now(ET_TZ)


def us_open(t=None):
    t = t or et_now(); return t.weekday() < 5 and (9, 30) <= (t.hour, t.minute) < (16, 0)


def rsi2_prep(max_age=600):
    if _rsi2["d"] is None or time.time() - _rsi2["t"] > max_age:
        r = requests.get(RSI2_URL, params=dict(t=int(time.time())), timeout=30); r.raise_for_status(); _rsi2.update(t=time.time(), d=r.json())
    return _rsi2["d"]


def _usj_path():
    return os.path.join(DATA, "us_journal.json")


def us_journal():
    try:
        return json.load(open(_usj_path()))
    except Exception:  # noqa: BLE001
        return dict(pos={}, closed=[], realized=0.0)


def save_us_journal(J):
    tmp = _usj_path() + ".tmp"; json.dump(J, open(tmp, "w"), indent=1); os.replace(tmp, _usj_path())


def _rsi_now(p, s):
    au = (s["au"] + max(p - s["close"], 0)) / 2; ad = (s["ad"] + max(s["close"] - p, 0)) / 2
    return 100.0 if ad == 0 else 100 - 100 / (1 + au / ad)


def _us_days(since, t):
    import numpy as np
    return int(np.busday_count(since, t.date().isoformat()))


def us_plan():
    """Live buy and sell rows for the RSI(2) system."""
    P = rsi2_prep(); ST = P["stocks"]; J = us_journal(); t = et_now()
    note = None; snap = {}; outside = {}
    if not (moomoo.enabled and moomoo.trade_on):
        note = "moomoo trading is off on the server (MOOMOO_ENABLED=1 and MOOMOO_TRADE=1 in .env, with OpenD running)."
    else:
        try:
            syms = sorted(set(P["signals"]) | set(P.get("watch", [])) | set(J["pos"])); key = t.date().isoformat() + ":" + ",".join(syms)
            c0 = _MMC.get("usplan")
            if c0 and c0[1] == key and time.time() - c0[0] < (30 if us_open(t) else 300):   # 24 Nov 2026: cache (page speed)
                snap, held = c0[2], c0[3]
            else:
                snap = moomoo.snapshot(syms); held = moomoo.us_positions(); _MMC["usplan"] = (time.time(), key, snap, held)
            outside = {k: v for k, v in held.items() if k not in J["pos"]}
        except Exception as ex:  # noqa: BLE001
            note = f"couldn't reach moomoo OpenD: {str(ex)[:160]}"
    live = bool(snap) and us_open(t)
    slot = (US_CAPITAL + J.get("realized", 0.0)) / US_SLOTS; free = US_SLOTS - len(J["pos"])
    buys = []
    for sym in list(dict.fromkeys(P["signals"] + P.get("watch", []))):
        s = ST.get(sym); q = snap.get(sym)
        if not s:
            continue
        px = q["last"] if q and live else s["close"]
        r = _rsi_now(px, s) if live else s["rsi2"]
        ok = px > s["above"] and r < 10
        if not ok and not (sym in P["signals"] and not live):
            continue
        skip = ""
        if sym in J["pos"]:
            skip = "already held by this system"
        elif sym in outside:
            skip = "you hold it outside this system"
        elif free <= 0:
            skip = f"all {US_SLOTS} slots full"
        elif not live:
            skip = "send near the US close (15:45-15:58 New York) when prices are live"
        elif q and abs(q["prev"] / s["close"] - 1) > 0.01:
            skip = "moomoo's previous close doesn't match the data (split?) - skipped"
        qty = math.floor(slot / px) if px > 0 else 0
        buys.append(dict(id=f"US-{sym}", symbol=sym, name=s.get("name", ""), price=round(px, 2), rsi=round(r, 1), qty=qty,
                         limit=round(px * (1 + US_LIMIT_BUF), 2), stop=round(px - 3 * s["atr14"], 2), sell_above=round(s["exit_above"], 2),
                         live=live, skip=skip))
    buys.sort(key=lambda b: b["rsi"])
    sells = []
    for sym, p in J["pos"].items():
        s = ST.get(sym) or {}; q = snap.get(sym)
        px = q["last"] if q else None; days = _us_days(p["date"], t)
        why = ("price above the 5-day average" if px and s.get("exit_above") and px > s["exit_above"] else
               f"{days} trading days held (limit 7)" if days >= 7 else "")
        sells.append(dict(id=f"USX-{sym}", symbol=sym, qty=p["qty"], entry=p["entry"], stop=p["stop"], price=px, days=days,
                          state=p.get("state", "open"), sell=bool(why) and p.get("state") == "open", why=why or "hold",
                          pnl=round((px - p["entry"]) * p["qty"], 2) if px else None))
    return dict(asof=P["asof"], et=t.strftime("%Y-%m-%d %H:%M"), us_open=us_open(t), live_prices=live, note=note,
                env=getattr(moomoo, "env_name", "SIMULATE"), mode="LIVE" if is_live() else "DRY RUN", slot=round(slot, 2),
                capital=US_CAPITAL, realized=round(J.get("realized", 0.0), 2), buys=buys, sells=sells, closed=J.get("closed", [])[-20:])


# ------------------------------------------------------------------ US holdings you bought yourself (16 Nov 2026)
# Positions bought in moomoo by hand from the app's US plan. ALERTS ONLY: the server never sells these. Kept in
# DATA/us_watch.json on the server (never in the public repo). Checked every loop during US hours with Yahoo prices.
US_SYS = {"ATH": "Monthly ATH", "TF": "Trend 9/21", "RT": "Breakout retest", "T921": "9/21 trend", "MY": "My pick"}


# 17 Nov 2026: the same holdings tracker for ASX shares (DATA/asx_watch.json); each holding carries an account label
WMK = {"US": dict(name="US", tz="America/New_York", ysuf="", idx="^GSPC", idx_name="S&P 500", cur="USD"),
       "ASX": dict(name="ASX", tz="Australia/Sydney", ysuf=".AX", idx="^AXJO", idx_name="ASX 200", cur="AUD")}


def mk_now(mk):
    from zoneinfo import ZoneInfo
    return et_now() if mk == "US" else datetime.now(ZoneInfo(WMK[mk]["tz"]))


def ysym_of(sym, mk):
    return sym.replace(".", "-") if mk == "US" else sym + WMK[mk]["ysuf"]


def _usw_path(mk="US"):
    return os.path.join(DATA, "us_watch.json" if mk == "US" else f"{mk.lower()}_watch.json")


def us_watch_load(mk="US"):
    try:
        return json.load(open(_usw_path(mk)))
    except Exception:  # noqa: BLE001
        return {}


def us_watch_save(W, mk="US"):
    tmp = _usw_path(mk) + ".tmp"; json.dump(W, open(tmp, "w"), indent=1); os.replace(tmp, _usw_path(mk))


class USWatchItem(BaseModel):
    symbol: str
    qty: float
    entry: float
    stop: float
    target: float | None = None
    system: str = "My pick"
    since: str | None = None          # buy date (YYYY-MM-DD), for the journal's entry chart
    acct: str = ""                    # account label, e.g. Alphanomics / Personal (17 Nov 2026)


class USWatch(BaseModel):
    items: list[USWatchItem] = []
    remove: list[str] = []


@app.get("/api/us/watch")
def us_watch_get(_=Depends(auth)):
    return _watch_get("US")


@app.get("/api/asx/watch")
def asx_watch_get(_=Depends(auth)):
    return _watch_get("ASX")


@app.post("/api/asx/watch")
def asx_watch_set(body: USWatch, _=Depends(auth)):
    return _watch_set(body, "ASX")


@app.post("/api/asx/watch/trail")
def asx_watch_trail_now(_=Depends(auth)):
    return dict(results=us_watch_eod(mk_now("ASX"), manual=True, mk="ASX"))


def _watch_get(mk):
    W = us_watch_load(mk); out = []
    for sym, w in sorted(W.items()):
        q = None
        try:
            q = yq(sym, mk)
        except Exception:  # noqa: BLE001
            pass
        px = q["ltp"] if q else None
        out.append(dict(symbol=sym, **w, price=px, to_stop=round((px / w["stop"] - 1) * 100, 1) if px and w.get("stop") else None,
                        pnl=round((px - w["entry"]) * w["qty"], 2) if px else None))
    try:
        last = json.load(open(os.path.join(DATA, "us_trail.json" if mk == "US" else f"{mk.lower()}_trail.json")))
    except Exception:  # noqa: BLE001
        last = None
    return dict(items=out, us_open=us_open(et_now()) if mk == "US" else mkt_open(mk), trail=last, mk=mk, cur=WMK[mk]["cur"])


@app.post("/api/us/watch")
def us_watch_set(body: USWatch, _=Depends(auth)):
    return _watch_set(body, "US")


def _watch_set(body, mk):
    W = us_watch_load(mk)
    for it in body.items:
        sym = re.sub(r"[^A-Z0-9.\-]", "", it.symbol.upper())[:10]
        if not sym or it.qty <= 0 or it.entry <= 0 or it.stop <= 0 or it.stop >= it.entry * 1.5:
            raise HTTPException(400, f"check {it.symbol}: qty, entry and stop must be positive")
        sysn = US_SYS.get(it.system, it.system)[:30]
        old = W.get(sym, {}); day = mk_now(mk).date().isoformat(); st = round(it.stop, 2)
        log = list(old.get("stop_log") or [])
        if not log or log[-1][1] != st:
            log.append([day, st, "set"])
        W[sym] = dict(qty=it.qty, entry=round(it.entry, 2), stop=st, target=round(it.target, 2) if it.target else None,
                      system=sysn, since=(it.since if it.since and re.match(r"^\d{4}-\d{2}-\d{2}$", it.since) else None) or old.get("since") or day,
                      stop0=old.get("stop0") or st, stop_log=log[-60:], acct=(it.acct or old.get("acct") or ("Personal" if mk == "ASX" else ""))[:20])
    J = us_journal_load(mk); moved = []
    for sym in body.remove:
        w = W.pop(sym.upper(), None)
        if w:                                        # 17 Nov 2026: a holding that leaves the list waits in the journal for its sale price
            J.append(_jrow(sym.upper(), w, None, None, "removed from the list - enter the sale price", cur=WMK[mk]["cur"])); moved.append(sym.upper())
    if moved:
        us_journal_save(J, mk)
    us_watch_save(W, mk)
    return dict(ok=True, n=len(W), pending=moved)


# ------------------------------------------------------------------ US trade journal (17 Nov 2026)
# Every moomoo trade that leaves "Your moomoo holdings" is kept here with its entry, initial and last stop, the stop moves,
# the sale price and date, P&L in US$ and A$, % and R (P&L per share / initial risk per share). A holding removed without a
# price stays "pending" until the app sends the sale price.
def _usj_path2(mk="US"):
    return os.path.join(DATA, "us_trades.json" if mk == "US" else f"{mk.lower()}_trades.json")


def us_journal_load(mk="US"):
    try:
        return json.load(open(_usj_path2(mk)))
    except Exception:  # noqa: BLE001
        return []


def us_journal_save(J, mk="US"):
    tmp = _usj_path2(mk) + ".tmp"; json.dump(J, open(tmp, "w"), indent=1); os.replace(tmp, _usj_path2(mk))


_FX = {"t": 0, "v": None}


def audusd():
    if _FX["v"] and time.time() - _FX["t"] < 6 * 3600:
        return _FX["v"]
    try:
        v = float(yq("AUDUSD=X", "RAW")["ltp"]); _FX.update(t=time.time(), v=v)
    except Exception:  # noqa: BLE001
        v = _FX["v"] or 0.65
    return v


def _jrow(sym, w, exit_px, date_, reason, fees=0.0, cur="USD"):
    return dict(id=f"{sym}-{w.get('since', '')}-{int(time.time() * 1000) % 10**8}", symbol=sym, qty=w["qty"], entry=w["entry"],
                stop0=w.get("stop0") or w.get("stop"), stop_last=w.get("stop"), stop_log=w.get("stop_log") or [], system=w.get("system"),
                since=w.get("since"), exit=exit_px, closed=date_, reason=reason, fees=fees,
                fx=audusd() if exit_px and cur == "USD" else None, cur=cur, acct=w.get("acct") or "",
                status="closed" if exit_px else "pending")


def _jcalc(r):
    r = dict(r)
    if r.get("exit"):
        q, e, x, s0 = r["qty"], r["entry"], r["exit"], r.get("stop0") or r["entry"]
        pnl = (x - e) * q - (r.get("fees") or 0); cu = r.get("cur") or "USD"; fx = None if cu != "USD" else (r.get("fx") or audusd())
        r.update(pnl=round(pnl, 2), pnl_aud=None if cu == "INR" else round(pnl, 2) if cu == "AUD" else round(pnl / fx, 2), pnl_pct=round((x / e - 1) * 100, 2),
                 r_mult=round((x - e) / (e - s0), 2) if e > s0 else None,
                 days=(date.fromisoformat(r["closed"]) - date.fromisoformat(r["since"])).days if r.get("closed") and r.get("since") else None)
    return r


def _entry_ctx(sym, date_, mk="US"):
    """Top-down context for the journal's entry line: market (S&P 500 / Nifty 50 vs its 200-day on that day), then sector /
    theme / stock strength and the system note from that market's plan row (today's plan if the stock is still in it)."""
    ctx = {}
    idx, name = {"US": ("%5EGSPC", "S&P 500"), "ASX": ("%5EAXJO", "ASX 200")}.get(mk, ("%5ENSEI", "Nifty 50"))
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{idx}", params=dict(interval="1d", range="2y"),
                         headers={"User-Agent": "Mozilla/5.0 (Trend Desk personal app)"}, timeout=15)
        res = r.json()["chart"]["result"][0]; cl = res["indicators"]["quote"][0]["close"]
        tt = [datetime.fromtimestamp(x, timezone.utc).date().isoformat() for x in res["timestamp"]]
        S = [(d, c) for d, c in zip(tt, cl) if c is not None and d <= date_]
        if len(S) >= 200:
            c = [x[1] for x in S]; m200 = sum(c[-200:]) / 200
            ctx.update(idx_name=name, idx=round(c[-1], 2), idx_200=round(m200, 2), idx_up=c[-1] > m200, idx_1m=round((c[-1] / c[-22] - 1) * 100, 1))
            if mk == "US":
                ctx.update(spx=ctx["idx"], spx_200=ctx["idx_200"], spx_up=ctx["idx_up"], spx_1m=ctx["idx_1m"])
    except Exception:  # noqa: BLE001
        pass
    try:
        P = plan() if mk == "IN" else mkt_plan(mk)
        row = next((x for k in ("top", "swing", "more", "watch", "missed") for x in (P.get(k) or []) if x.get("symbol") == sym), None)
        if row:
            ctx.update({k: row.get(k) for k in ("system", "note", "sector", "sector_rs", "sector_pct", "theme", "theme_rs", "theme_pct",
                                                 "stock_rs", "rs_rating", "group", "lane", "score", "base_months", "why")})
            ctx["plan_asof"] = P.get("asof")
    except Exception:  # noqa: BLE001
        pass
    return ctx


@app.get("/api/us/snap")
def us_snap(symbol: str, date_: str = "", _=Depends(auth)):
    return _snap(symbol, date_, "US")


@app.get("/api/asx/snap")
def asx_snap(symbol: str, date_: str = "", _=Depends(auth)):
    return _snap(symbol, date_, "ASX")


@app.get("/api/in/snap")
def in_snap(symbol: str, date_: str = "", _=Depends(auth)):
    return _snap(symbol, date_, "IN")


def _snap(symbol, date_, mk):
    """17 Nov 2026: the daily chart as it looked on the buy date (130 bars up to and including that day) with EMA 9 / EMA 21 /
    150-day (~30-week) average, for the journal. Frozen on first request (DATA/us_snaps) so it never changes afterwards."""
    sym = re.sub(r"[^A-Z0-9.&\-]", "", symbol.upper())[:20]
    ysym = requests.utils.quote(sym + ".NS" if mk == "IN" else ysym_of(sym, mk))
    today = (ist_now() if mk == "IN" else mk_now(mk)).date().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_ or ""):
        raise HTTPException(400, "date_ must be YYYY-MM-DD")
    d = os.path.join(DATA, {"US": "us_snaps", "IN": "in_snaps"}.get(mk, mk.lower() + "_snaps")); os.makedirs(d, exist_ok=True); f = os.path.join(d, f"{re.sub(r'[^A-Z0-9.-]', '_', sym)}_{date_}_v2.json")
    if os.path.exists(f):
        return json.load(open(f))
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{ysym}", params=dict(interval="1d", range="2y"),
                     headers={"User-Agent": "Mozilla/5.0 (Trend Desk personal app)"}, timeout=15)
    r.raise_for_status(); res = r.json()["chart"]["result"][0]; q = res["indicators"]["quote"][0]
    keep = [i for i in range(len(res["timestamp"])) if None not in (q["open"][i], q["high"][i], q["low"][i], q["close"][i])]
    t = [datetime.fromtimestamp(res["timestamp"][i], timezone.utc).date().isoformat() for i in keep]
    O, H, L, C = ([q[k][i] for i in keep] for k in ("open", "high", "low", "close"))
    upto = [i for i, x in enumerate(t) if x <= date_]
    if not upto:
        raise HTTPException(404, "no prices before that date")
    e = upto[-1]; a = max(0, e - 129)
    e9, e21 = _ema_list(C, 9), _ema_list(C, 21)
    s150 = [sum(C[max(0, i - 149):i + 1]) / (i + 1 - max(0, i - 149)) if i >= 149 else None for i in range(len(C))]
    rd = lambda v: [None if x is None else round(x, 2) for x in v[a:e + 1]]  # noqa: E731
    out = dict(symbol=sym, date=date_, bar=t[e], t=t[a:e + 1], o=rd(O), h=rd(H), l=rd(L), c=rd(C), e9=rd(e9), e21=rd(e21), s150=rd(s150),
               hi52=round(max(H[max(0, e - 251):e + 1]), 2), ctx=_entry_ctx(sym, date_, mk), cur={"US": "USD", "IN": "INR"}.get(mk, "AUD"))
    # 17 Nov 2026: monthly candles for trades taken on the monthly chart (Monthly ATH): months before the buy month from
    # Yahoo's monthly series, the buy month built from the daily bars up to the buy day (so it is frozen too)
    try:
        mm = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{ysym}", params=dict(interval="1mo", range="10y"),
                          headers={"User-Agent": "Mozilla/5.0 (Trend Desk personal app)"}, timeout=15).json()["chart"]["result"][0]
        qm = mm["indicators"]["quote"][0]; ym = date_[:7]
        M = [(datetime.fromtimestamp(ts, timezone.utc).date().isoformat()[:7], qm["open"][i], qm["high"][i], qm["low"][i], qm["close"][i])
             for i, ts in enumerate(mm["timestamp"]) if None not in (qm["open"][i], qm["high"][i], qm["low"][i], qm["close"][i])]
        M = [x for x in M if x[0] < ym]
        cur = [i for i in range(e + 1) if t[i][:7] == ym]
        if cur:
            M.append((ym, O[cur[0]], max(H[i] for i in cur), min(L[i] for i in cur), C[e]))
        M = M[-72:]; mc = [x[4] for x in M]
        sma10 = [round(sum(mc[i - 9:i + 1]) / 10, 2) if i >= 9 else None for i in range(len(mc))]
        out["m"] = dict(t=[x[0] + "-01" for x in M], o=[round(x[1], 2) for x in M], h=[round(x[2], 2) for x in M], l=[round(x[3], 2) for x in M],
                        c=[round(x[4], 2) for x in M], sma10=sma10, prior_ath=round(max(x[2] for x in M[:-1]), 2) if len(M) > 1 else None)
    except Exception as ex:  # noqa: BLE001
        log("us_snap_monthly", symbol=sym, error=str(ex)[:120])
    if t[e] < today:          # freeze only once that day has closed
        json.dump(out, open(f, "w"))
    return out


# ------------------------------------------------------------------ automatic journal from moomoo fills (17 Nov 2026)
# With OpenD running on this server (MOOMOO_ENABLED=1), every fill on the REAL US account is read (read only: no unlock,
# no orders): a BUY adds or tops up "Your moomoo holdings" (Trend 9/21: stop = EMA 21, at most 4% under the fill); a SELL
# moves the shares to the trade journal at the fill price (reason "stop" when it filled at or under the stop). Each fill
# is used once (DATA/us_deals_seen.json). Fills that match what was typed in by hand are only marked as seen.
def _seen_path():
    return os.path.join(DATA, "us_deals_seen.json")


def us_fill_sync():
    if not getattr(moomoo, "enabled", False):
        return dict(ok=False, why="moomoo is off on the server (OpenD not set up)")
    try:
        deals = moomoo.us_deals()
    except Exception as ex:  # noqa: BLE001
        log("us_fill_error", error=str(ex)[:200]); return dict(ok=False, why=str(ex)[:120])
    try:
        seen = set(json.load(open(_seen_path())))
    except Exception:  # noqa: BLE001
        seen = set()
    W = us_watch_load(); J = us_journal_load(); n_b = n_s = 0
    try:
        P = mkt_plan("US"); plan = {r["symbol"]: r for k in ("top", "swing", "more") for r in (P.get(k) or [])}
    except Exception:  # noqa: BLE001
        plan = {}
    for dl in deals:
        if dl["deal_id"] in seen:
            continue
        seen.add(dl["deal_id"]); sym, q, px, d = dl["sym"], dl["qty"], dl["price"], dl["time"][:10]
        if dl["side"] == "BUY":
            w = W.get(sym)
            if w and abs(w["entry"] / px - 1) < 0.003 and abs(w["qty"] - q) < 1e-6:
                if w.get("since", "") > d:
                    w["since"] = d                      # typed in by hand: just fix the buy date
                continue
            if not w and any(x["symbol"] == sym and abs(x["entry"] / px - 1) < 0.003 and (x.get("since") or "") >= d for x in J):
                continue                                # already in the journal (typed in by hand)
            if w:                                       # top-up: average price
                tot = w["qty"] + q; w["entry"] = round((w["entry"] * w["qty"] + px * q) / tot, 4); w["qty"] = tot
            else:
                try:
                    _, lvl, _ = us_trail_levels(sym, "Trend 9/21", px)
                except Exception:  # noqa: BLE001
                    lvl = px * 0.96
                st = round(min(lvl, px * 0.96), 2); src = (plan.get(sym) or {}).get("system")
                W[sym] = dict(qty=q, entry=round(px, 4), stop=st, target=None, system="Trend 9/21", since=d, stop0=st,
                              stop_log=[[d, st, "set"]], source=src or "moomoo fill")
                alert("filled", sym, f"US {sym}: bought {q:g} at {px:.2f} (moomoo). Journal started; stop {st:.2f} (Trend 9/21) - set it in moomoo, GTC.",
                      key=f"usdeal:{dl['deal_id']}", mk="US")
            n_b += 1
        else:
            w = W.get(sym)
            pend = next((x for x in J if x["symbol"] == sym and x.get("status") == "pending"), None)
            done = next((x for x in J if x["symbol"] == sym and x.get("status") == "closed" and x.get("closed") == d
                         and x.get("exit") and abs(x["exit"] / px - 1) < 0.003), None)
            if done:
                continue
            if pend:
                pend.update(exit=round(px, 4), closed=d, status="closed", fx=audusd(), reason="sold (moomoo fill)")
            elif w:
                why = "stop" if px <= w["stop"] * 1.005 else "sold"
                if q < w["qty"] - 1e-6:
                    J.append(_jrow(sym, dict(w, qty=q), round(px, 4), d, why)); w["qty"] = round(w["qty"] - q, 6)
                else:
                    J.append(_jrow(sym, w, round(px, 4), d, why)); W.pop(sym)
            else:
                continue
            r = _jcalc(J[-1] if not pend else pend)
            alert("exit" if r.get("pnl", 0) < 0 else "raised", sym, f"US {sym}: sold {q:g} at {px:.2f} (moomoo). Journal: {r.get('pnl', 0):+.2f} US$ "
                  f"({r.get('pnl_pct', 0):+.1f}%, {r.get('r_mult') if r.get('r_mult') is not None else '-'}R).", key=f"usdeal:{dl['deal_id']}", mk="US")
            n_s += 1
    us_watch_save(W); us_journal_save(J)
    json.dump(sorted(seen)[-5000:], open(_seen_path(), "w"))
    return dict(ok=True, buys=n_b, sells=n_s, deals=len(deals))


@app.post("/api/us/journal/sync")
def us_journal_sync_now(_=Depends(auth)):
    return us_fill_sync()


class JournalReq(BaseModel):
    action: str                       # close | edit | add | delete
    symbol: str = ""
    id: str = ""
    exit: float | None = None
    date: str | None = None
    reason: str = ""
    fees: float = 0.0
    qty: float | None = None
    entry: float | None = None
    stop0: float | None = None
    system: str = ""
    since: str | None = None


# ------------------------------------------------------------------ India trade journal (17 Nov 2026)
# Same journal as the US one, in rupees, filled automatically from Angel One (read only):
#  - trades the app placed or adopted: when sync() sees them sold or stopped, with their stop history (first GTT stop, raises);
#    a GTT exit is first recorded at an estimated price and corrected from Angel's trade book with the real fill price
#  - trades you place yourself in Angel: each delivery BUY in the trade book starts an open trade (stop from the plan row, else
#    Trend 9/21: EMA 21, at most 4% under the fill), each SELL closes it at the fill price
# Angel's trade book only shows today, so it is read every 10 minutes 09:15-20:00 IST. Past trades: paste them in the app.
def _inj_path(n):
    return os.path.join(DATA, n)


def _jl(n, default):
    try:
        return json.load(open(_inj_path(n)))
    except Exception:  # noqa: BLE001
        return default


def _js(n, v):
    tmp = _inj_path(n) + ".tmp"; json.dump(v, open(tmp, "w"), indent=1); os.replace(tmp, _inj_path(n))


def in_journal_load():
    return _jl("in_trades.json", [])


def in_journal_save(J):
    _js("in_trades.json", J)


def in_manual_load():
    return _jl("in_manual.json", {})


def in_manual_save(M):
    _js("in_manual.json", M)


def _in_row(sym, w, exit_px, date_, reason, src, est=False):
    r = _jrow(sym, w, exit_px, date_, reason)
    r.update(cur="INR", fx=None, src=src, est=est)
    return r


def in_journal_from_app(sym, e, px, day, reason, est):
    try:
        L = e.get("stop_log") or []
        w = dict(qty=e.get("qty") or 0, entry=round(float(e.get("entry") or 0), 2), stop=e.get("gtt_trigger") or e.get("stop"),
                 stop0=(L[0][1] if L else None) or e.get("gtt_trigger") or e.get("stop"), stop_log=L, system=e.get("system") or e.get("kind"),
                 since=e.get("filled") or e.get("since"))
        if not (w["qty"] and w["entry"] and px):
            return
        r_ = _in_row(sym, w, round(float(px), 2), day, reason, "app", est)
        if e.get("basket"):                                   # 16 Dec 2026: basket performance needs the basket on closed rows too
            r_.update(basket=e.get("basket"), basket_name=e.get("basket_name"), basket_system=e.get("basket_system"))
        J = in_journal_load(); J.append(r_); in_journal_save(J)
    except Exception as ex:  # noqa: BLE001
        log("in_journal_error", symbol=sym, error=str(ex)[:160])


def _in_stop_for(sym, px):
    """(system, stop) for a buy you placed yourself: the plan row's system and stop if the stock is in today's plan,
    otherwise Trend 9/21 (EMA 21, at most 4% under the fill)."""
    try:
        P = plan(); row = next((x for k in ("top", "swing", "more", "watch") for x in (P.get(k) or []) if x.get("symbol") == sym), None)
        if row and row.get("stop") and row["stop"] < px:
            return row.get("system") or "My pick", round(float(row["stop"]), 2)
    except Exception:  # noqa: BLE001
        pass
    try:
        e21 = chart_read(sym).get("ema21")
    except Exception:  # noqa: BLE001
        e21 = None
    return "Trend 9/21", round(min(e21 or px, px * 0.96), 2)


def in_fill_sync():
    if not hasattr(broker, "trades"):
        return dict(ok=False, why="this broker has no trade book")
    try:
        fills = broker.trades()
    except Exception as ex:  # noqa: BLE001
        log("in_fill_error", error=str(ex)[:200]); return dict(ok=False, why=angel_msg(ex) if "angel_msg" in globals() else str(ex)[:120])
    day = ist_now().date().isoformat()
    seen = set(_jl("in_fills_seen.json", [])); A = _jl("in_hold_avg.json", {})
    try:                                            # remember each holding's average price, for sales of shares bought before the journal
        acc = account_cached(0)
        A.update({h["symbol"]: [h["qty"], h.get("avg")] for h in acc["holdings"] if h["qty"] > 0 and h.get("avg")})
    except Exception:  # noqa: BLE001
        pass
    APP = journal(); TJ = in_journal_load(); M = in_manual_load(); n_b = n_s = 0
    for f in fills:
        fid = f"{day}:{f['id']}"
        if fid in seen or f.get("exchange") not in (None, "NSE", "BSE") or str(f.get("product") or "DELIVERY").upper() not in ("DELIVERY", "CNC"):
            continue
        sym, q, px = f["symbol"], float(f["qty"]), float(f["price"])
        if not (q > 0 and px > 0):
            continue
        managed = sym in APP and not sym.startswith("_") and APP[sym].get("state") in ("open", "pending", "exiting")
        if f["side"] == "BUY":
            seen.add(fid)
            if managed:
                continue                                # the app's own trade: tracked by sync()
            m = M.get(sym)
            if m:
                tot = m["qty"] + q; m["entry"] = round((m["entry"] * m["qty"] + px * q) / tot, 4); m["qty"] = tot
            else:
                sysn, st = _in_stop_for(sym, px)
                M[sym] = dict(qty=q, entry=round(px, 4), stop=st, stop0=st, system=sysn, since=day, stop_log=[[day, st, "set"]], src="Angel fill")
                alert("filled", sym, f"Bought {q:g} {sym} at ₹{px:,.2f} in Angel. Journal started; stop ₹{st:,.2f} ({sysn}). "
                      "Adopt it in the app if you want the protective stop placed for you.", key=f"infill:{fid}")
            n_b += 1
            continue
        # SELL
        app_row = next((x for x in TJ if x["symbol"] == sym and x.get("closed") == day and x.get("src") == "app"), None)
        if managed and not app_row:
            continue                                    # not seen as sold by sync() yet: try again next run
        seen.add(fid)
        if app_row:
            if app_row.get("est"):
                app_row.update(exit=round(px, 2), est=False); n_s += 1
            continue
        m = M.get(sym)
        if m:
            why = "stop" if px <= m["stop"] * 1.005 else "sold"
            if q < m["qty"] - 1e-6:
                TJ.append(_in_row(sym, dict(m, qty=q), round(px, 2), day, why, "Angel fill")); m["qty"] = round(m["qty"] - q, 6)
            else:
                TJ.append(_in_row(sym, m, round(px, 2), day, why, "Angel fill")); M.pop(sym)
        elif sym in A:                                  # bought before the journal: entry = Angel's average price, no stop on record
            avg = float(A[sym][1])
            TJ.append(_in_row(sym, dict(qty=q, entry=round(avg, 2), stop=None, stop0=None, system="older holding", since=None),
                              round(px, 2), day, "sold in Angel", "Angel fill"))
        else:
            continue
        r = _jcalc(TJ[-1]); n_s += 1
        alert("exit" if (r.get("pnl") or 0) < 0 else "raised", sym, f"Sold {q:g} {sym} at ₹{px:,.2f} in Angel. Journal: ₹{r.get('pnl', 0):+,.0f} ({r.get('pnl_pct', 0):+.1f}%).",
              key=f"infill:{fid}")
    in_manual_save(M); in_journal_save(TJ); _js("in_hold_avg.json", A); _js("in_fills_seen.json", sorted(seen)[-5000:])
    return dict(ok=True, buys=n_b, sells=n_s, fills=len(fills))


@app.post("/api/in/journal/sync")
def in_journal_sync_now(_=Depends(auth)):
    return in_fill_sync()


def _jstats(C):
    if not C:
        return {}
    wins = [r for r in C if r["pnl"] > 0]; Rs = [r["r_mult"] for r in C if r.get("r_mult") is not None]
    st = dict(n=len(C), wins=len(wins), win_rate=round(len(wins) / len(C) * 100, 1), pnl=round(sum(r["pnl"] for r in C), 2),
              avg_r=round(sum(Rs) / len(Rs), 2) if Rs else None, best=max(r["pnl"] for r in C), worst=min(r["pnl"] for r in C))
    if all(r.get("pnl_aud") is not None for r in C):
        st["pnl_aud"] = round(sum(r["pnl_aud"] for r in C), 2)
    return st


@app.get("/api/baskets/perf")
def baskets_perf(_=Depends(auth)):
    """16 Dec 2026 (Amritpal: "I want to track their performance too"): every basket the app bought, as ONE position - money in,
    value now (open stocks at the live price), realised P&L of stocks already sold, % return, days held, its stocks."""
    try:
        acc = account_cached(60); px = {h["symbol"]: h.get("ltp") for h in acc["holdings"]}
    except Exception:  # noqa: BLE001
        px = {}
    B = {}
    def bk(e, sym):
        k = e.get("basket") or "?"
        return B.setdefault(k, dict(id=k, name=e.get("basket_name") or k, system=e.get("basket_system"), since=None, stocks=[],
                                    invested=0.0, value=0.0, realised=0.0, open_n=0, closed_n=0))
    for sym, e in journal().items():
        if sym.startswith("_") or e.get("kind") != "BASKET" or e.get("state") not in ("open", "pending"):
            continue
        b = bk(e, sym); q = float(e.get("qty") or 0); ent = float(e.get("entry") or 0); p = float(px.get(sym) or 0) or ent
        since = str(e.get("filled") or e.get("since") or "")[:10]; b["since"] = min(filter(None, [b["since"], since])) if since else b["since"]
        if e.get("state") == "open":
            b["invested"] += q * ent; b["value"] += q * p; b["open_n"] += 1
        b["stocks"].append(dict(symbol=sym, state=e.get("state"), qty=q, entry=round(ent, 2), price=round(p, 2),
                                pct=round((p / ent - 1) * 100, 1) if ent else None))
    for r in in_journal_load():
        if not r.get("basket") or r.get("status") != "closed":
            continue
        b = bk(r, r.get("symbol")); q = float(r.get("qty") or 0); ent = float(r.get("entry") or 0); ex = float(r.get("exit") or 0)
        b["invested"] += q * ent; b["value"] += q * ex; b["realised"] += q * (ex - ent); b["closed_n"] += 1
        since = str(r.get("since") or "")[:10]; b["since"] = min(filter(None, [b["since"], since])) if since else b["since"]
        b["stocks"].append(dict(symbol=r.get("symbol"), state="closed", qty=q, entry=round(ent, 2), price=round(ex, 2),
                                pct=round((ex / ent - 1) * 100, 1) if ent else None, closed=r.get("closed"), why=r.get("reason")))
    out = []
    for b in B.values():
        b["pnl"] = round(b["value"] - b["invested"], 0); b["pct"] = round((b["value"] / b["invested"] - 1) * 100, 2) if b["invested"] else None
        b["state"] = "open" if b["open_n"] else "closed"
        try:
            b["days"] = (ist_now().date() - date.fromisoformat(b["since"])).days if b["since"] else None
        except Exception:  # noqa: BLE001
            b["days"] = None
        b["invested"], b["value"], b["realised"] = round(b["invested"], 0), round(b["value"], 0), round(b["realised"], 0)
        out.append(b)
    out.sort(key=lambda b: (b["state"] != "open", -(b["pct"] or 0)))
    tot_in = sum(b["invested"] for b in out); tot_v = sum(b["value"] for b in out)
    return dict(baskets=out, n_open=sum(1 for b in out if b["state"] == "open"), invested=round(tot_in), value=round(tot_v),
                pnl=round(tot_v - tot_in), pct=round((tot_v / tot_in - 1) * 100, 2) if tot_in else None)


@app.get("/api/in/journal")
def in_journal_get(_=Depends(auth)):
    J = [_jcalc(r) for r in in_journal_load()]
    C = [r for r in J if r.get("status") == "closed"]
    try:
        acc = account_cached(30); px = {h["symbol"]: h.get("ltp") for h in acc["holdings"]}
        px.update({p["symbol"]: p.get("ltp") for p in acc.get("positions") or [] if p.get("ltp")})
    except Exception:  # noqa: BLE001
        px = {}
    H = []
    for sym, e in journal().items():                 # the app's open trades
        if sym.startswith("_") or e.get("state") != "open" or not e.get("qty"):
            continue
        L = e.get("stop_log") or []; stop = e.get("gtt_trigger") or e.get("stop")
        H.append(dict(symbol=sym, qty=e["qty"], entry=round(float(e.get("entry") or 0), 2), stop=stop, stop0=(L[0][1] if L else None) or stop,
                      stop_log=L, system=e.get("system") or e.get("kind"), since=e.get("filled") or e.get("since"), src="app"))
    for sym, m in in_manual_load().items():          # your own Angel buys
        H.append(dict(m, symbol=sym, src="Angel fill"))
    for h in H:
        p = px.get(h["symbol"])
        if p:
            h.update(price=p, pnl=round((p - h["entry"]) * h["qty"], 2))
    return dict(trades=sorted(J, key=lambda r: (r.get("status") != "pending", r.get("closed") or "")), stats=_jstats(C), open=H, cur="INR",
                auto=hasattr(broker, "trades"))


@app.post("/api/in/journal")
def in_journal_post(body: JournalReq, _=Depends(auth)):
    J = in_journal_load(); day = ist_now().date().isoformat(); sym = re.sub(r"[^A-Z0-9.&\-]", "", body.symbol.upper())[:20]
    if body.action == "close":                     # a buy of yours sold: price typed in (normally the trade book does this)
        M = in_manual_load(); m = M.get(sym)
        if not m or not body.exit or body.exit <= 0:
            raise HTTPException(400, "open trade and sale price needed")
        if body.qty and 0 < body.qty < m["qty"]:
            J.append(_in_row(sym, dict(m, qty=body.qty), round(body.exit, 2), body.date or day, body.reason or "sold", "typed")); m["qty"] -= body.qty
        else:
            M.pop(sym); J.append(_in_row(sym, m, round(body.exit, 2), body.date or day, body.reason or "sold", "typed"))
        in_manual_save(M)
    elif body.action == "edit":
        r = next((x for x in J if x["id"] == body.id), None)
        if not r:
            raise HTTPException(404, "trade not found")
        if body.exit:
            r.update(exit=round(body.exit, 2), status="closed", est=False)
        if body.date:
            r["closed"] = body.date
        if body.stop0:
            r["stop0"] = body.stop0
        if body.fees:
            r["fees"] = body.fees
    elif body.action == "add":
        if not (sym and body.qty and body.entry and body.exit and body.stop0):
            raise HTTPException(400, "symbol, qty, entry, exit and stop needed")
        w = dict(qty=body.qty, entry=body.entry, stop=body.stop0, stop0=body.stop0, system=US_SYS.get(body.system, body.system or "My pick"),
                 since=body.since or day, stop_log=[[body.since or day, body.stop0, "set"]])
        J.append(_in_row(sym, w, round(body.exit, 2), body.date or day, body.reason or "sold", "typed"))
    elif body.action == "delete":
        J = [x for x in J if x["id"] != body.id]
    else:
        raise HTTPException(400, "unknown action")
    in_journal_save(J)
    return dict(ok=True, n=len(J))


@app.get("/api/asx/journal")
def asx_journal_get(_=Depends(auth)):
    return _journal_get("ASX")


@app.post("/api/asx/journal")
def asx_journal_post(body: JournalReq, _=Depends(auth)):
    return _journal_post(body, "ASX")


@app.get("/api/us/journal")
def us_journal_get(_=Depends(auth)):
    return _journal_get("US")


def _journal_get(mk):
    J = [_jcalc(r) for r in us_journal_load(mk)]
    C = [r for r in J if r.get("status") == "closed"]
    st = {}
    if C:
        wins = [r for r in C if r["pnl"] > 0]; Rs = [r["r_mult"] for r in C if r.get("r_mult") is not None]
        st = dict(n=len(C), wins=len(wins), win_rate=round(len(wins) / len(C) * 100, 1), pnl=round(sum(r["pnl"] for r in C), 2),
                  pnl_aud=round(sum(r["pnl_aud"] for r in C), 2), avg_r=round(sum(Rs) / len(Rs), 2) if Rs else None,
                  best=max(r["pnl"] for r in C), worst=min(r["pnl"] for r in C))
    return dict(trades=sorted(J, key=lambda r: (r.get("status") != "pending", r.get("closed") or ""), reverse=False), stats=st, fx=audusd(),
                auto=bool(getattr(moomoo, "enabled", False)) and mk == "US", cur=WMK[mk]["cur"])


@app.post("/api/us/journal")
def us_journal_post(body: JournalReq, _=Depends(auth)):
    return _journal_post(body, "US")


def _journal_post(body, mk):
    J = us_journal_load(mk); day = mk_now(mk).date().isoformat(); sym = re.sub(r"[^A-Z0-9.\-]", "", body.symbol.upper())[:10]
    cu = WMK[mk]["cur"]
    if body.action == "close":                     # sold in moomoo: move the holding to the journal
        W = us_watch_load(mk); w = W.get(sym)
        if not w or not body.exit or body.exit <= 0:
            raise HTTPException(400, "holding and sale price needed")
        if body.qty and 0 < body.qty < w["qty"]:      # part sale
            part = dict(w, qty=body.qty); w["qty"] = round(w["qty"] - body.qty, 6)
            J.append(_jrow(sym, part, round(body.exit, 4), body.date or day, body.reason or "sold", body.fees, cu))
        else:
            W.pop(sym); J.append(_jrow(sym, w, round(body.exit, 4), body.date or day, body.reason or "sold", body.fees, cu))
        us_watch_save(W, mk)
    elif body.action == "edit":
        r = next((x for x in J if x["id"] == body.id), None)
        if not r:
            raise HTTPException(404, "trade not found")
        if body.exit:
            r["exit"] = round(body.exit, 4); r["status"] = "closed"; r["fx"] = r.get("fx") or (audusd() if cu == "USD" else None)
            r["reason"] = body.reason or ("sold" if (r.get("reason") or "").startswith("removed") else r.get("reason"))
        if body.date:
            r["closed"] = body.date
        elif r.get("exit") and not r.get("closed"):
            r["closed"] = day
        if body.fees:
            r["fees"] = body.fees
    elif body.action == "add":                     # a past trade typed in by hand
        if not (sym and body.qty and body.entry and body.exit and body.stop0):
            raise HTTPException(400, "symbol, qty, entry, exit and stop needed")
        w = dict(qty=body.qty, entry=body.entry, stop=body.stop0, stop0=body.stop0, system=US_SYS.get(body.system, body.system or "My pick"),
                 since=body.since or day)
        J.append(_jrow(sym, w, round(body.exit, 4), body.date or day, body.reason or "sold", body.fees, cu))
    elif body.action == "delete":
        J = [x for x in J if x["id"] != body.id]
    else:
        raise HTTPException(400, "unknown action")
    us_journal_save(J, mk)
    return dict(ok=True, n=len(J))


def us_watch_check(t=None, mk="US"):
    """Market hours: stop hit, within 3% of the stop, target reached; plus the plan's sell signals. Alerts only."""
    W = us_watch_load(mk)
    if not W:
        return
    t = t or mk_now(mk); day = t.date().isoformat(); N = WMK[mk]["name"]; K = "usw" if mk == "US" else mk.lower() + "w"
    for sym, w in W.items():
        try:
            q = yq(sym, mk)
        except Exception:  # noqa: BLE001
            continue
        px = q.get("ltp"); lo = q.get("low") or px
        if not px:
            continue
        if lo <= w["stop"]:
            if not w.get("stop_hit"):
                w["stop_hit"] = dict(day=day, low=round(lo, 2), stop=w["stop"]); us_watch_save(W, mk)
            alert("stop", sym, f"{N} {sym}: stop {w['stop']:.2f} hit (low {lo:.2f}, now {px:.2f}). You hold {w['qty']:g} in moomoo; sell there.",
                  key=f"{K}stop:{sym}:{day}", mk=mk)
        elif px <= w["stop"] * 1.03:
            alert("exit", sym, f"{N} {sym}: {px:.2f}, within 3% of the stop {w['stop']:.2f}.", key=f"{K}near:{sym}:{day}", mk=mk)
        if w.get("target") and px >= w["target"]:
            why = ("Breakout retest rule: take the profit." if w.get("system") == "Breakout retest" else
                   f"{w.get('system')} has no fixed target: the system keeps holding with its trailing stop; booking here is your call.")
            alert("raised", sym, f"{N} {sym}: target {w['target']:.2f} reached ({px:.2f}). {why}", key=f"{K}tgt:{sym}:{day}", mk=mk)
    try:
        P = mkt_plan(mk)
        for e in P.get("exits") or []:
            sym = e.get("symbol"); w = W.get(sym)
            if w and (not e.get("system") or e.get("system") == w.get("system")):
                alert("exit", sym, f"{N} {sym}: sell signal ({e.get('system')}): {e.get('why') or 'exit rule met'}. Sell {w['qty']:g} at the next open.",
                      key=f"{K}exit:{sym}:{P.get('asof')}", mk=mk)
    except Exception as ex:  # noqa: BLE001
        log("us_watch_error", error=str(ex)[:200])


def ydaily(sym, rng="1y", raw=False):
    """Daily closes from Yahoo (split-adjusted, not dividend-adjusted, like TradingView). raw: sym is already Yahoo's."""
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym if raw else sym.replace('.', '-')}", params=dict(interval="1d", range=rng),
                     headers={"User-Agent": "Mozilla/5.0 (Trend Desk personal app)"}, timeout=15)
    r.raise_for_status(); res = r.json()["chart"]["result"][0]
    c = res["indicators"]["quote"][0]["close"]
    out = [(datetime.fromtimestamp(t, timezone.utc).date().isoformat(), x) for t, x in zip(res["timestamp"], c) if x is not None]
    return [d for d, _ in out], [x for _, x in out]


def _ema_list(c, n):
    k = 2 / (n + 1); e = c[0]; out = []
    for x in c:
        e = x * k + e * (1 - k); out.append(e)
    return out


def us_trail_levels(sym, system, entry, mk="US"):
    """(exit_signal, new_stop, note) from the last close. Trend 9/21: stop = EMA 21 (at least 4% under the entry at the
    start), exit = daily close with EMA 9 below EMA 21. Monthly ATH: stop = 30-week SMA, exit = weekly close below it."""
    t, c = ydaily(ysym_of(sym, mk), raw=True)
    if system == "Monthly ATH":
        wk = {}
        for d, x in zip(t, c):
            y, w, _ = date.fromisoformat(d).isocalendar(); wk[(y, w)] = x
        wc = [wk[k] for k in sorted(wk)]
        sma = sum(wc[-30:]) / 30
        return wc[-1] < sma, math.floor(sma * 100) / 100, f"weekly close {wc[-1]:.2f}, 30-week average {sma:.2f}"
    e9, e21 = _ema_list(c, 9), _ema_list(c, 21)
    return e9[-1] < e21[-1], math.floor(e21[-1] * 100) / 100, f"close {c[-1]:.2f}, EMA 9 {e9[-1]:.2f}, EMA 21 {e21[-1]:.2f}"


def us_watch_eod(t=None, manual=False, mk="US"):
    """After each US close (or "Check stops now"): sell alerts, and raise every stop to today's level (EMA 21 / 30-week
    average), never lower; one alert lists the stops to move in moomoo. Like the India daily stop raise."""
    W = us_watch_load(mk)
    if not W:
        return []
    t = t or mk_now(mk); day = t.date().isoformat(); friday = t.weekday() == 4; raised = []; out = []; N = WMK[mk]["name"]; K = "usw" if mk == "US" else mk.lower() + "w"
    for sym, w in W.items():
        sysn = w.get("system")
        if sysn not in ("Trend 9/21", "Monthly ATH"):
            continue
        try:
            ex, lvl, note = us_trail_levels(sym, sysn, w["entry"], mk)
        except Exception as e:  # noqa: BLE001
            log("us_trail_error", symbol=sym, error=str(e)[:160]); out.append(dict(symbol=sym, result="no data")); continue
        w["last"] = dict(day=day, note=note, level=lvl, exit=ex)
        if ex and (sysn == "Trend 9/21" or friday) and not manual:
            why = "EMA 9 closed below EMA 21" if sysn == "Trend 9/21" else "weekly close below the 30-week average"
            alert("exit", sym, f"{N} {sym}: sell signal ({sysn}): {why} ({note}). Sell {w['qty']:g} at the next open in moomoo.",
                  key=f"{K}trail-exit:{sym}:{day}", mk=mk)
        if lvl > w["stop"] * 1.0025:                     # ignore moves under 0.25% (cents are not worth an order change)
            old = w["stop"]; w["stop_prev"] = old; w["stop"] = lvl; w["stop_set"] = day
            w["stop_log"] = (w.get("stop_log") or [])[-59:] + [[day, lvl, "raised"]]
            raised.append(f"{sym} {old:.2f} → {lvl:.2f}"); out.append(dict(symbol=sym, result="raised", old=old, new=lvl))
        else:
            out.append(dict(symbol=sym, result="kept", new=w["stop"]))
    us_watch_save(W, mk)
    json.dump(dict(day=day, at=datetime.now(timezone.utc).isoformat(timespec="minutes"), results=out),
              open(os.path.join(DATA, "us_trail.json" if mk == "US" else f"{mk.lower()}_trail.json"), "w"))
    if raised:
        alert("raised", "", f"{N} stops to move in moomoo (GTC, same quantity): " + "; ".join(raised) + ".", key=f"{K}raise:{day}:{len(raised)}", mk=mk)
    return out


@app.post("/api/us/watch/trail")
def us_watch_trail_now(_=Depends(auth)):
    return dict(results=us_watch_eod(et_now(), manual=True))


_CONDOR = {"t": 0}


def condor_alerts():
    """16 Nov 2026: 'pause after a big move' iron condor setups (tools/condor_signal.py -> data/scan/condor_signal.json).
    One phone alert per index per signal day while the entry window is open. Watch only."""
    if time.time() - _CONDOR["t"] < 1200:
        return
    _CONDOR["t"] = time.time()
    try:
        if ENV.get("PLAN_FILE"):
            d = json.load(open(os.path.join(os.path.dirname(ENV["PLAN_FILE"]), "condor_signal.json")))
        else:
            r = requests.get(PLAN_URL.rsplit("/", 1)[0] + "/condor_signal.json", timeout=30); r.raise_for_status(); d = r.json()
    except Exception as ex:  # noqa: BLE001
        log("condor_error", error=str(ex)[:160]); return
    for x in d.get("rows", []):
        if x.get("status") != "ON" or x.get("grade", "good" if x.get("tested") else "weak") != "good":
            continue
        tag = "" if x.get("key") == "NIFTY" else " (tested on a price model; Nifty on real prices)"
        txt = (f"{'US ' if x.get('market') == 'US' else ''}{x['name']}: iron condor setup ON{tag}. Moved {x['move10']:+.1f}% in 10 days, "
               f"3-day range {x['range3']:.1f}%. Sell {x['short_call']:g} CE / {x['short_put']:g} PE, buy {x['long_call']:g} CE / {x['long_put']:g} PE, "
               f"expiry {x['expiry_day']} ({x['days_to_expiry']} trading days). {x.get('how', '')}.")
        alert("setup", x["key"], txt, key=f"condor:{x['key']}:{x.get('date')}", mk="US" if x.get("market") == "US" else "NSE")


# ------------------------------------------------------------------ trend line alerts (17 Nov 2026)
# Line through the 2 latest major swing lows (lowest low with 5 days each side). Rising line only. Alerts: price comes
# back to the line after being >1% above it for 5 days (the 3rd touch, then 4th ...) and a daily close below it (break).
# Watch only, not a tested buy signal.
TL_K = 5


def _tl_path():
    return os.path.join(DATA, "tl_watch.json")


def tl_load():
    try:
        return json.load(open(_tl_path()))
    except Exception:  # noqa: BLE001
        return {}


def tl_save(W):
    json.dump(W, open(_tl_path(), "w"), indent=1)


def yohlc(sym, mk, rng="1y"):
    y = sym if sym.startswith("^") else (sym.replace(".", "-") if mk == "US" else sym + ".NS")
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{y}", params=dict(interval="1d", range=rng),
                     headers={"User-Agent": "Mozilla/5.0 (Trend Desk personal app)"}, timeout=15)
    r.raise_for_status(); res = r.json()["chart"]["result"][0]; q = res["indicators"]["quote"][0]
    rows = [(datetime.fromtimestamp(t, timezone.utc).date().isoformat(), q["high"][i], q["low"][i], q["close"][i])
            for i, t in enumerate(res["timestamp"]) if None not in (q["high"][i], q["low"][i], q["close"][i])]
    return [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows], [r[3] for r in rows]


def best_line(l, c, m=None, K=3, tol=0.001):
    import numpy as _np
    """17 Nov 2026: the latest pair of swing lows (lowest low with K bars each side) that a trader would join: the line
    runs through both wick lows, no candle between them pokes below it, and no close after the 2nd low is under it.
    Rising only. Returns (a, b, slope) or None."""
    l = _np.asarray(l, float); c = _np.asarray(c, float); m = len(c) if m is None else m
    piv = [i for i in range(K, m - K) if l[i] == l[i - K:i + K + 1].min()]
    for j in range(len(piv) - 1, -1, -1):
        b = piv[j]
        if b < m - 250:
            break
        after = _np.arange(b + 1, m)
        for k in range(j - 1, -1, -1):
            a = piv[k]
            if b - a < 5:
                continue
            if b - a > 250:
                break
            if l[a] >= l[b]:
                continue
            s = (l[b] - l[a]) / (b - a)
            if (l[a + 1:b] < (l[a] + s * (_np.arange(a + 1, b) - a)) * (1 - tol)).any():
                continue
            if len(after) and (c[b + 1:m] < l[b] + s * (after - b)).any():
                continue
            return int(a), int(b), float(s)
    return None


def tl_line(t, h, l, c, today=None):
    """Line through the latest 2 swing lows that no candle cuts (best_line). today = the live (unfinished) bar's date:
    it is not used to pick the line."""
    n = len(c); m = n - 1 if today and t and t[-1] == today else n
    r = best_line(l, c, m)
    if not r:
        return None
    a, b, s = r
    line = lambda i: l[b] + s * (i - b)  # noqa: E731
    touches, armed = 2, False
    for i in range(b + 1, n - 1):                      # earlier returns to the line after the 2nd swing low
        if i >= b + 5 and all(c[k] > line(k) * 1.01 for k in range(i - 5, i)):
            armed = True
        if armed and l[i] <= line(i) * 1.01:
            touches += 1; armed = False
    i = n - 1; armed_now = i >= b + 5 and all(c[k] > line(k) * 1.01 for k in range(i - 5, i))
    return dict(a_d=t[a], a_l=round(l[a], 2), b_d=t[b], b_l=round(l[b], 2), slope=round(s, 4), rising=s > 0, line=round(line(i), 2),
                day=t[i], low=round(l[i], 2), close=round(c[i], 2), dist=round((c[i] / line(i) - 1) * 100, 2), armed=armed_now,
                touches=touches, below=c[i] < line(i))


def tl_check(mk, eod=False):
    W = tl_load(); cur = "$" if mk == "US" else "Rs "
    for sym, w in W.items():
        if w.get("mk", "NSE") != mk:
            continue
        try:
            t, h, l, c = yohlc(sym, mk)
            today = (et_now() if mk == "US" else ist_now()).date().isoformat()
            L = tl_line(t, h, l, c, None if eod else today)
        except Exception as ex:  # noqa: BLE001
            log("tl_error", symbol=sym, error=str(ex)[:160]); continue
        if not L:
            continue
        w["last"] = L; lid = f"{sym}:{L['a_d']}:{L['b_d']}"
        pre = "US " if mk == "US" else ""
        lows = f"swing lows {L['a_d'][5:]} {cur}{L['a_l']:g} and {L['b_d'][5:]} {cur}{L['b_l']:g}"
        if not L["rising"]:
            continue
        if not eod and L["armed"] and L["low"] <= L["line"] * 1.01:
            n = L["touches"] + 1; nth = {3: "3rd"}.get(n, f"{n}th")
            alert("setup", sym, f"{pre}{sym}: {nth} touch of its rising trend line ({lows}). Line {cur}{L['line']:g}, low {cur}{L['low']:g}, "
                  f"now {cur}{L['close']:g}. Watch only: a hold here is the classic buy, a close below breaks the trend.",
                  key=f"tltouch:{lid}:{L['day']}", mk=mk)
        if eod and L["below"]:
            alert("exit", sym, f"{pre}{sym}: closed {cur}{L['close']:g}, below its rising trend line {cur}{L['line']:g} ({lows}). Trend line broken.",
                  key=f"tlbreak:{lid}", mk=mk)
    tl_save(W)


_TLS = {"t": 0, "d": None}


def tl_scan_load():
    if _TLS["d"] is not None and time.time() - _TLS["t"] < 1200:
        return _TLS["d"]
    if ENV.get("PLAN_FILE"):
        d = json.load(open(os.path.join(os.path.dirname(ENV["PLAN_FILE"]), "trendline.json")))
    else:
        r = requests.get(PLAN_URL.rsplit("/", 1)[0] + "/trendline.json", timeout=30); r.raise_for_status(); d = r.json()
    _TLS.update(t=time.time(), d=d)
    return d


def _wd_between(a, b):
    """Weekdays after date a up to and including date b."""
    n, d = 0, a
    while d < b:
        d += timedelta(days=1); n += d.weekday() < 5
    return n


def tl_scan_alerts(mks):
    """17 Nov 2026: every stock / index from tools/trendline_scan.py whose rising line (2 latest swing lows) is armed and
    within 4%: one phone alert when today's low comes within 1% of the line (the 3rd touch). Watch only."""
    try:
        D = tl_scan_load()
    except Exception as ex:  # noqa: BLE001
        log("tl_scan_error", error=str(ex)[:160]); return
    for r in D.get("rows", []):
        if r.get("mk") not in mks or not r.get("armed") or r.get("dist", 99) > 4:
            continue
        try:
            q = yq(r["y"], "RAW")
        except Exception:  # noqa: BLE001
            continue
        if not q.get("ltp") or not q.get("t"):
            continue
        qd = datetime.fromtimestamp(q["t"], timezone.utc).date()
        if qd.isoformat() <= r["day"]:
            continue                                   # no new session since the scan
        line = r["line_next"] + r["slope"] * max(0, _wd_between(date.fromisoformat(r["day"]), qd) - 1)
        res = r.get("side") == "res"
        x = (q.get("high") or q["ltp"]) if res else (q.get("low") or q["ltp"])
        if (x < line * 0.99) if res else (x > line * 1.01):
            continue
        n = r.get("touches", 2) + 1; nth = {3: "3rd"}.get(n, f"{n}th")
        kind = "index" if r.get("kind") == "index" else "stock"; cur = "Rs " if r["mk"] == "NSE" and kind == "stock" else ""
        if r.get("flat"):
            what = "swing high" if res else "swing low"
            txt = (f"{r['symbol']} ({kind}): {'up' if res else 'down'} to its {what} level {cur}{line:,.2f} from {r['b_d'][5:]} "
                   f"({'high' if res else 'low'} {cur}{x:,.2f}, now {cur}{q['ltp']:,.2f}). {'Resistance' if res else 'Support'} level, watch only.")
        elif res:
            slope = "falling" if r["slope"] < 0 else "rising"
            txt = (f"{r['symbol']} ({kind}): {nth} time at its {slope} resistance line (swing highs {r['a_d'][5:]} {cur}{r['a_l']:g} "
                   f"and {r['b_d'][5:]} {cur}{r['b_l']:g}). Line {cur}{line:,.2f}, high {cur}{x:,.2f}, now {cur}{q['ltp']:,.2f}. Watch only.")
        else:
            txt = (f"{r['symbol']} ({kind}): {nth} time at its rising trend line (swing lows {r['a_d'][5:]} {cur}{r['a_l']:g} "
                   f"and {r['b_d'][5:]} {cur}{r['b_l']:g}). Line {cur}{line:,.2f}, low {cur}{x:,.2f}, now {cur}{q['ltp']:,.2f}. Watch only, not a tested buy.")
        alert("setup", r["symbol"], txt, key=f"tl{'lv' if r.get('flat') else ''}{'res' if res else 'touch'}:{r['symbol']}:{r['a_d']}:{r['b_d']}:{qd.isoformat()}",
              mk="US" if r["mk"] == "US" else "NSE" if r["mk"] == "NSE" else None)


class TLItem(BaseModel):
    symbol: str
    mk: str = "NSE"
    remove: bool = False


@app.get("/api/tl")
def tl_get(_=Depends(auth)):
    W = tl_load(); out = []; changed = False
    for sym, w in sorted(W.items()):
        L = w.get("last")
        if not L or L.get("day", "") < (date.today() - timedelta(days=1)).isoformat():
            try:
                L = tl_line(*yohlc(sym, w.get("mk", "NSE"))); w["last"] = L; changed = True
            except Exception as ex:  # noqa: BLE001
                L = dict(error=str(ex)[:80])
        out.append(dict(symbol=sym, mk=w.get("mk", "NSE"), **(L or {"error": "fewer than 2 swing lows"})))
    if changed:
        tl_save(W)
    return dict(items=out)


@app.get("/api/tl/bars")
def tl_bars(sym: str, mk: str = "NSE", _=Depends(auth)):
    """Daily candles for the app's trend line chart (last 160 days)."""
    sym = re.sub(r"[^A-Za-z0-9.\-&^=]", "", sym.upper())[:20]
    y = sym if sym.startswith("^") else (sym.replace(".", "-") if mk == "US" else sym + ".NS")
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{y}", params=dict(interval="1d", range="1y"),
                         headers={"User-Agent": "Mozilla/5.0 (Trend Desk personal app)"}, timeout=15)
        r.raise_for_status(); res = r.json()["chart"]["result"][0]; q = res["indicators"]["quote"][0]
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(400, f"no prices for {sym}: {str(ex)[:60]}")
    keep = [i for i in range(len(res["timestamp"])) if None not in (q["open"][i], q["high"][i], q["low"][i], q["close"][i])][-160:]
    out = dict(t=[datetime.fromtimestamp(res["timestamp"][i], timezone.utc).date().isoformat() for i in keep])
    for k in ("open", "high", "low", "close"):
        out[k[0]] = [round(q[k][i], 2) for i in keep]
    return out


@app.post("/api/tl")
def tl_set(body: TLItem, _=Depends(auth)):
    sym = re.sub(r"[^A-Za-z0-9.\-&]", "", body.symbol.upper())[:20]
    if not sym or body.mk not in ("NSE", "US"):
        raise HTTPException(400, "symbol and market NSE or US")
    W = tl_load()
    if body.remove:
        W.pop(sym, None); tl_save(W); return dict(ok=True)
    try:
        L = tl_line(*yohlc(sym, body.mk))
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(400, f"no prices for {sym}: {str(ex)[:60]}")
    W[sym] = dict(mk=body.mk, added=date.today().isoformat(), last=L); tl_save(W)
    return dict(ok=True, item=dict(symbol=sym, mk=body.mk, **(L or {})))


_HIST = {}


@app.get("/api/history")
def history(mk: str = "NSE", syms: str = "", rng: str = "1y", _=Depends(auth)):
    """16 Nov 2026: daily closes for the portfolio chart (Yahoo; NSE symbols get .NS, ^ indices as given). Cached 1 hour."""
    if rng not in ("3mo", "6mo", "1y", "2y"):
        raise HTTPException(400, "range must be 3mo, 6mo, 1y or 2y")
    out = {}
    for sym in [x for x in syms.split(",") if x][:80]:
        sym = re.sub(r"[^A-Za-z0-9.\-^&]", "", sym)[:20]
        y = sym if sym.startswith("^") else (sym.replace(".", "-") if mk == "US" else sym + ".NS")
        k = (y, rng); c = _HIST.get(k)
        if c and time.time() - c[0] < 3600:
            out[sym] = c[1]; continue
        try:
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{y}", params=dict(interval="1d", range=rng),
                             headers={"User-Agent": "Mozilla/5.0 (Trend Desk personal app)"}, timeout=15)
            r.raise_for_status(); res = r.json()["chart"]["result"][0]
            cl = res["indicators"]["quote"][0]["close"]
            d = dict(t=[datetime.fromtimestamp(ts, timezone.utc).date().isoformat() for ts, x in zip(res["timestamp"], cl) if x is not None],
                     c=[round(x, 4) for x in cl if x is not None])
            _HIST[k] = (time.time(), d); out[sym] = d
        except Exception as ex:  # noqa: BLE001
            out[sym] = dict(error=str(ex)[:80])
    return out


# ------------------------------------------------------------------ F&O / MCX positions watch (17 Nov 2026)
# Option / futures positions in the Angel account (MCX, NFO), read only, put into a trend system on the underlying futures:
#   short view (put bought, call or futures sold): exit when the underlying CLOSES above its 10-day high; target = a break of
#   its 20-day low (Turtle 20/10 mirrored; not tested on the short side). Long view: the mirror. Alerts after the close
#   (MCX 23:30 IST, NFO 15:30), plus 7 days before expiry. Never places or closes an order.
FO_RULE = {"trend": "Trend levels on the underlying futures: exit on a close beyond the 10-day high/low against you, target a 20-day break in your favour"}


def fo_load():
    try:
        return json.load(open(os.path.join(DATA, "fo_watch.json")))
    except Exception:  # noqa: BLE001
        return {}


def fo_save(W):
    tmp = os.path.join(DATA, "fo_watch.json.tmp"); json.dump(W, open(tmp, "w"), indent=1); os.replace(tmp, os.path.join(DATA, "fo_watch.json"))


def _fo_short(it):
    return (it.get("opt") == "PE" and it["netqty"] > 0) or (it.get("opt") == "CE" and it["netqty"] < 0) or (not it.get("opt") and it["netqty"] < 0)


def _fo_closed_candles(it):
    C = broker.candles_ex(it["und_exchange"], it["und_token"], 60)
    t = ist_now(); close_at = (23, 35) if it["und_exchange"] == "MCX" else (15, 35)
    if C and C[-1][0] == t.date().isoformat() and (t.hour, t.minute) < close_at:
        C = C[:-1]
    return C


def fo_levels(it):
    C = _fo_closed_candles(it)
    if len(C) < 22:
        return None
    last = C[-1]; prev10, prev20 = C[-11:-1], C[-21:-1]
    hi10, lo10 = max(x[2] for x in prev10), min(x[3] for x in prev10)
    hi20, lo20 = max(x[2] for x in prev20), min(x[3] for x in prev20)
    short = _fo_short(it)
    stop, tgt = (hi10, lo20) if short else (lo10, hi20)
    exit_ = last[4] > hi10 if short else last[4] < lo10
    hit = last[3] < lo20 if short else last[2] > hi20
    return dict(day=last[0], close=round(last[4], 2), stop=round(stop, 2), target=round(tgt, 2), exit=bool(exit_), target_hit=bool(hit),
                view="short" if short else "long", to_stop_pct=round((stop / last[4] - 1) * 100 * (1 if short else -1), 2))


def _fo_days_left(it):
    try:
        return (datetime.strptime(it["expiry"], "%d%b%Y").date() - ist_now().date()).days
    except Exception:  # noqa: BLE001
        return None


@app.get("/api/fo/positions")
def fo_positions(_=Depends(auth)):
    W = fo_load()
    try:
        P = broker.fo_positions()
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't read Angel positions: {str(ex)[:120]}")
    return dict(positions=[dict(p, tracked=p["tsym"] in W) for p in P])


class FOReq(BaseModel):
    action: str            # add | remove
    tsym: str
    system: str = "trend"


@app.post("/api/fo/watch")
def fo_watch_set(body: FOReq, _=Depends(auth)):
    W = fo_load()
    if body.action == "remove":
        W.pop(body.tsym, None); fo_save(W); return dict(ok=True)
    p = next((x for x in broker.fo_positions() if x["tsym"] == body.tsym), None)
    if not p:
        raise HTTPException(404, "that position isn't open in Angel")
    exp = None
    try:
        exp = datetime.strptime(p["expiry"], "%d%b%Y").date()
    except Exception:  # noqa: BLE001
        pass
    und = (p["exchange"], p["tsym"], p["token"]) if not p.get("opt") else None
    if p.get("opt"):
        f = broker.fut_for(p["exchange"], p["name"], exp or ist_now().date())
        if not f:
            raise HTTPException(404, f"no {p['name']} futures found for the option's underlying")
        und = (p["exchange"], f[1], f[2])
    mult = round(p["pnl"] / ((p["ltp"] - p["avg"]) * p["netqty"]), 4) if p["ltp"] != p["avg"] and p["netqty"] else None
    it = dict(p, system=body.system, rule=FO_RULE.get(body.system, body.system), und_exchange=und[0], und_tsym=und[1], und_token=und[2],
              mult=mult, since=ist_now().date().isoformat(), status="open")
    lv = None
    try:
        lv = fo_levels(it)
    except Exception as ex:  # noqa: BLE001
        log("fo_levels_error", tsym=body.tsym, error=str(ex)[:160])
    it["levels"] = lv; W[body.tsym] = it; fo_save(W)
    return dict(ok=True, item=it)


@app.get("/api/fo/watch")
def fo_watch_get(_=Depends(auth)):
    W = fo_load(); out = []
    try:
        P = {x["tsym"]: x for x in broker.fo_positions()}
    except Exception:  # noqa: BLE001
        P = None
    for k, it in W.items():
        it = dict(it); p = (P or {}).get(k)
        if p:
            it.update(ltp=p["ltp"], pnl=p["pnl"], netqty=p["netqty"], avg=p["avg"])
        elif P is not None:
            it["status"] = "not in Angel any more"
        try:
            it["und_ltp"] = broker.ltp_ex(it["und_exchange"], it["und_tsym"], it["und_token"])
        except Exception:  # noqa: BLE001
            it["und_ltp"] = None
        it["days_left"] = _fo_days_left(it)
        out.append(it)
    return dict(items=out)


def fo_check(eod=True):
    """after the close: refresh levels, alert exits / targets / expiry. Alerts only."""
    W = fo_load()
    if not W:
        return []
    day = ist_now().date().isoformat(); out = []
    for k, it in W.items():
        if it.get("status") != "open":
            continue
        try:
            lv = fo_levels(it)
        except Exception as ex:  # noqa: BLE001
            log("fo_check_error", tsym=k, error=str(ex)[:160]); continue
        if not lv:
            continue
        it["levels"] = lv; out.append(dict(tsym=k, **lv)); und = it["und_tsym"]
        if lv["exit"]:
            alert("exit", k, f"{k}: exit signal — {und} closed {lv['close']:,.0f}, {'above its 10-day high' if lv['view'] == 'short' else 'below its 10-day low'} "
                  f"{lv['stop']:,.0f}. The trend turned against the {lv['view']} view; exit at the next session in Angel.", key=f"foexit:{k}:{lv['day']}")
        elif lv["target_hit"]:
            alert("raised", k, f"{k}: target — {und} broke its 20-day {'low' if lv['view'] == 'short' else 'high'} {lv['target']:,.0f}. Book it, or keep it with the 10-day exit "
                  f"({lv['stop']:,.0f}) as the stop.", key=f"fotgt:{k}:{lv['day']}")
        d = _fo_days_left(it)
        if d is not None and d <= 7:
            alert("exit", k, f"{k}: {d} days to expiry. Time value falls fast now; decide to exit or roll.", key=f"foexp:{k}:{day}")
    fo_save(W)
    return out


@app.post("/api/fo/check")
def fo_check_now(_=Depends(auth)):
    return dict(results=fo_check())


# ------------------------------------------------------------------ intraday option candles (17 Nov 2026)
# 5 / 15 / 60-minute candles of a live NFO option from Angel, with the same watch-only premium systems as the daily
# option charts (9/21 cross, 20-bar high close, close above the last top). Only contracts trading now (Angel has no expired ones).
_OPTC = {}
OPT_IV = {"1": ("ONE_MINUTE", 5), "5": ("FIVE_MINUTE", 30), "15": ("FIFTEEN_MINUTE", 60), "60": ("ONE_HOUR", 120)}


def _ema_l(v, n):
    k = 2 / (n + 1); e = v[0]; out = []
    for x in v:
        e = x * k + e * (1 - k); out.append(e)
    return out


def _cupclose(hh, cc, K=250, B=20, D=-0.15):
    """cup close (same rule as the day cup close in tools/cupclose.py): close above the highest high of the last K bars
    (signal bar excluded), that high at least B bars old, and the lowest close since it at least 15% below it."""
    n = len(hh)
    if n < B + 3:
        return None
    lo = max(0, n - 1 - K); win = hh[lo:n - 1]; a = lo + max(range(len(win)), key=lambda i: win[i]); rim = hh[a]
    if not (cc[-1] > rim and n - 1 - a >= B):
        return None
    seg = cc[a + 1:n - 1]; dep = (min(seg) / rim - 1) if seg else 0.0
    return (round(rim, 2), n - 1 - a, round(dep * 100, 1)) if dep <= D else None


def prem_systems(c, h=None):
    sig = []; n = len(c)
    if h is not None:
        cu = _cupclose(list(h), list(c))
        if cu:
            sig.append(f"cup close (rim {cu[0]}, {cu[1]} bars, {abs(cu[2])}% deep)")
    if n >= 25:
        e9, e21 = _ema_l(c, 9), _ema_l(c, 21)
        if any(e9[i] > e21[i] and e9[i - 1] <= e21[i - 1] for i in (n - 1, n - 2)) and c[-1] > e21[-1]:
            sig.append("9/21 cross up")
        if c[-1] > max(c[-21:-1]):
            sig.append("20-bar high close")
    top = None
    for i in range(1, n - 2):
        if c[i] > c[i - 1] and c[i] >= c[i + 1]:
            top = c[i]
    if top is not None and n >= 3 and c[-1] > top and c[-2] <= top:
        sig.append("Top Bottom buy (close above last top)")
    if n >= 16:                                                       # 18 Nov 2026: RSI(14) crossing above 60
        g = l_ = 0.0
        for i in range(1, 15):
            d_ = c[i] - c[i - 1]; g += max(d_, 0); l_ += max(-d_, 0)
        g /= 14; l_ /= 14; rs = []
        for i in range(15, n):
            d_ = c[i] - c[i - 1]; g = (g * 13 + max(d_, 0)) / 14; l_ = (l_ * 13 + max(-d_, 0)) / 14
            rs.append(100.0 if l_ == 0 else 100 - 100 / (1 + g / l_))
        if len(rs) >= 2 and rs[-1] > 60 >= rs[-2]:
            sig.append("RSI 60 cross")
    return sig, (round(top, 2) if top is not None else None)


def _resample(B, mins):
    """5-minute bars (iso time, o, h, l, c, v) -> mins-minute bars of the NSE session (anchored at 09:15 IST)."""
    out = []; cur = None
    for x in B:
        t = datetime.fromisoformat(x[0]); m = (t.hour * 60 + t.minute) - (9 * 60 + 15)
        key = (t.date(), m // mins)
        if cur and cur[0] == key:
            cur[1][2] = max(cur[1][2], x[2]); cur[1][3] = min(cur[1][3], x[3]); cur[1][4] = x[4]; cur[1][5] += x[5]
        else:
            if cur:
                out.append(tuple(cur[1]))
            cur = (key, [x[0], x[1], x[2], x[3], x[4], x[5]])
    if cur:
        out.append(tuple(cur[1]))
    return out


_OPTSCAN = {"running": False}
_OPT_TODAY = {}       # 18 Nov 2026: "SYM|CE" -> today's 5-minute bars + RSI(14) (from the scan's own candles, no extra Angel calls)


def _opt_today_load():
    """after a restart, today's option bars come back from disk (same IST day only)."""
    try:
        d = json.load(open(os.path.join(DATA, "opt_today.json")))
        day_ = str(ist_now().date())
        _OPT_TODAY.update({k: v for k, v in d.items() if v.get("day") == day_})
    except Exception:  # noqa: BLE001
        pass


def _rsi_series(c, n=14):
    out = [None] * len(c)
    if len(c) <= n:
        return out
    g = l_ = 0.0
    for i in range(1, n + 1):
        d_ = c[i] - c[i - 1]; g += max(d_, 0); l_ += max(-d_, 0)
    g /= n; l_ /= n; out[n] = 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)
    for i in range(n + 1, len(c)):
        d_ = c[i] - c[i - 1]; g = (g * (n - 1) + max(d_, 0)) / n; l_ = (l_ * (n - 1) + max(-d_, 0)) / n
        out[i] = 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)
    return out
_OPT_SEEN = set()     # (symbol, CE/PE, timeframe, signal, day) already logged to DATA/opt_events.jsonl (forward record)


def opt_intra_scan():
    """every ATM option of the nightly list: 5-minute candles from Angel (10 days), resampled to 15 and 60 minutes; the
    premium systems on each timeframe. One Angel call per contract (~440 calls, about 3 minutes). Watch only."""
    if _OPTSCAN["running"]:
        return
    _OPTSCAN["running"] = True
    try:
        if ENV.get("PLAN_FILE"):
            D = json.load(open(os.path.join(os.path.dirname(ENV["PLAN_FILE"]), "optscan.json")))
        else:
            D = requests.get(PLAN_URL.rsplit("/", 1)[0] + "/optscan.json", timeout=30).json()
        res = {}
        for r in D.get("rows") or []:
            for typ in ("CE", "PE"):
                if not r.get(typ.lower()):
                    continue
                try:
                    tk = broker.opt_token(r["symbol"], date.fromisoformat(r["expiry"]), r["strike"], typ)
                    if not tk:
                        continue
                    while _otr_busy():                     # 18 Nov 2026: the 5-minute option trader goes first
                        time.sleep(1)
                    B = broker.candles_int("NFO", tk[0], "FIVE_MINUTE", 10)
                except Exception as ex:  # noqa: BLE001
                    log("opt_intra_error", symbol=r["symbol"], error=str(ex)[:120]); continue
                if not B:
                    continue
                tf = {}
                for name, bars in (("5m", B), ("15m", _resample(B, 15)), ("1h", _resample(B, 60))):
                    sig, top = prem_systems([x[4] for x in bars], [x[2] for x in bars])
                    if sig:
                        tf[name] = sig
                # 18 Nov 2026: today's session VWAP of the option (5-minute bars) and where the last 5-minute / 1-hour close sits
                day_ = B[-1][0][:10]; S5 = [x for x in B if x[0][:10] == day_]; pv = vv = 0.0
                for x in S5:
                    pv += (x[2] + x[3] + x[4]) / 3 * x[5]; vv += x[5]
                vw = pv / vv if vv else None
                H1 = [x for x in _resample(B, 60) if x[0][:10] == day_]
                rs_ = _rsi_series([x[4] for x in B]); i0 = len(B) - len(S5)
                _OPT_TODAY[f"{r['symbol']}|{typ}"] = dict(day=day_, kind=r.get("kind"), t=[x[0][11:16] for x in S5], o=[x[1] for x in S5], h=[x[2] for x in S5],
                                                         l=[x[3] for x in S5], c=[x[4] for x in S5], v=[x[5] for x in S5],
                                                         rsi=[round(v, 1) if v is not None else None for v in rs_[i0:]],
                                                         rsi_prev=round(rs_[i0 - 1], 1) if i0 > 0 and rs_[i0 - 1] is not None else None,
                                                         cprev=[x[4] for x in B[max(0, i0 - 19):i0]])     # for the 20-bar Bollinger band
                res[f"{r['symbol']}|{typ}"] = dict(ltp=B[-1][4], at=B[-1][0], tf=tf, vwap=round(vw, 2) if vw else None,
                                                   a5=bool(vw and B[-1][4] > vw),
                                                   a60=bool(vw and H1 and (H1[-2][4] if len(H1) >= 2 else H1[-1][4]) > vw))   # last completed hour
                new = [(k_, x) for k_, L in tf.items() for x in L if (r["symbol"], typ, k_, x, B[-1][0][:10]) not in _OPT_SEEN]
                if new:
                    try:
                        spot = broker.ltp(r["symbol"]) if r.get("kind") != "index" else None
                    except Exception:  # noqa: BLE001
                        spot = None
                    with open(os.path.join(DATA, "opt_events.jsonl"), "a") as fh:
                        for k_, x in new:
                            _OPT_SEEN.add((r["symbol"], typ, k_, x, B[-1][0][:10]))
                            fh.write(json.dumps(dict(at=B[-1][0], sym=r["symbol"], typ=typ, tf=k_, sig=x, opt=B[-1][4], spot=spot,
                                                     both=len(L_ := tf.get(k_, [])) > 1)) + "\n")
        json.dump(dict(at=ist_now().isoformat(timespec="minutes"), items=res), open(os.path.join(DATA, "optscan_intra.json"), "w"))
        try:
            json.dump(_OPT_TODAY, open(os.path.join(DATA, "opt_today.json"), "w"), separators=(",", ":"))
        except Exception:  # noqa: BLE001
            pass
        log("opt_intra_scan", n=len(res), signals=sum(1 for v in res.values() if v["tf"]))
    except Exception as ex:  # noqa: BLE001
        log("opt_intra_scan_error", error=str(ex)[:200])
    finally:
        _OPTSCAN["running"] = False; _OPTSCAN["last"] = time.time()


@app.get("/api/opt/today_basket")
def opt_today_basket():
    """18 Nov 2026: today's 5-minute RSI-60 option basket from the last intraday scan (option-market statistics only, no account
    data - readable without the password so it can be checked from GitHub Actions). Rules as opt_bt.py; open trades valued at the
    latest bar."""
    import opt_bt
    I = _OPT_TODAY
    try:
        S = requests.get(PLAN_URL.rsplit("/", 1)[0] + "/optscan.json", timeout=20).json()["rows"]
        pq = requests.get(PLAN_URL.rsplit("/", 1)[0] + "/pcr.json", timeout=20).json()["rows"]
    except Exception:  # noqa: BLE001
        S, pq = [], {}
    row = {r["symbol"]: r for r in S}

    def syn(sym):
        r, C, P = row.get(sym), I.get(sym + "|CE"), I.get(sym + "|PE")
        if not (r and C and P and r.get("ce") and r.get("pe")):
            return {}
        y = r["strike"] + r["ce"]["close"] - r["pe"]["close"]; pm = dict(zip(P["t"], P["c"]))
        return {t: (r["strike"] + c - pm[t]) / y * 100 - 100 for t, c in zip(C["t"], C["c"]) if t in pm and y > 0}
    SY = {s_.split("|")[0]: None for s_ in I}
    for s_ in SY:
        SY[s_] = syn(s_)
    at = lambda m, t: ([m[x] for x in sorted(m) if x <= t] or [None])[-1]      # noqa: E731
    sec = opt_bt.sector_map(); T = []; W = []
    for sym in SY:
        C, P = I.get(sym + "|CE"), I.get(sym + "|PE")
        if not C or not P:
            continue
        for side, A, B in (("CE", C, P), ("PE", P, C)):
            def vw(X):
                pv = vv = 0.0; o_ = []
                for h, l_, c, v in zip(X["h"], X["l"], X["c"], X["v"]):
                    pv += (h + l_ + c) / 3 * v; vv += v; o_.append(pv / vv if vv else c)
                return o_
            va, vb = vw(A), vw(B); bi = {t: i for i, t in enumerate(B["t"])}; busy = -1
            cp = A.get("cprev") or []; bbu = opt_bt.bb_upper(cp + A["c"])[len(cp):]
            for i, t in enumerate(A["t"]):
                prev = A["rsi"][i - 1] if i else A.get("rsi_prev")
                if t >= "15:00" or i <= busy or A["rsi"][i] is None or prev is None or not (A["rsi"][i] > 60 >= prev):
                    continue
                j = bi.get(t)
                if j is None or not (A["c"][i] > va[i] and B["c"][j] < vb[j]):
                    continue
                tr = opt_bt.entry_sim(A["o"], A["h"], A["l"], A["c"], i, len(A["c"]) - 1)
                if tr is None:
                    if i + opt_bt.TRIG_BARS > len(A["c"]) - 1 and not any(A["l"][q] < A["l"][i] for q in range(i + 1, len(A["c"]))):
                        W.append(dict(s=sym, side=side, t=t, trig=A["h"][i], stop=A["l"][i]))     # buy-stop still waiting
                    continue
                e, risk, how, ex, k, fi = tr
                if how == "close":
                    how = "open"
                R = -1.0 if how == "SL" else 3.0 if how == "target" else (ex - e) / risk
                busy = k if how != "open" else 10 ** 9
                g = sec.get(sym); others = [at(SY[s2], t) for s2 in SY if s2 != sym and g and sec.get(s2) == g and SY[s2]]
                others = [v for v in others if v is not None]
                lot = (row.get(sym) or {}).get("lot") or 0
                T.append(dict(s=sym, d=A.get("day"), t=t, et=A["t"][fi], xt=A["t"][k], e=round(e, 2), x=round(ex, 2), lot=lot, bb=bool(bbu[i] is not None and A["c"][i] > bbu[i]),
                              pnl=round((ex - e) * lot - 0.01 * e * lot, 0), inv=round(e * lot, 0), side=side, how=how, R=round(R - 0.01 * e / risk, 3), pct=round((ex / e - 1.01) * 100, 2),
                              nf=at(SY.get("NIFTY") or {}, t), bn=at(SY.get("BANKNIFTY") or {}, t), idx=A.get("kind") == "index",
                              sec=round(sum(others) / len(others), 2) if len(others) >= 2 else None, pcrq=(pq.get(sym) or {}).get("q")))
    for t in T:                                         # open trades still hold their money: exit "time" = now
        if t["how"] == "open":
            t["xt"] = "15:31"
    res = opt_bt.summarise(T)
    for v in res.values():
        if isinstance(v, dict):
            v.pop("by_day", None)
    return dict(scan_at=_OPTSCAN.get("last"), contracts=len(I), last_bar=max((x["t"][-1] for x in I.values() if x["t"]), default=None),
                note="open trades valued at the latest 5-minute close; 1% cost per trade", results=res,
                trades=sorted(T, key=lambda x: x["t"])[-400:], waiting=W,
                entry="buy-stop above the signal candle's high for the next 3 candles; cancelled if its low breaks first")


@app.get("/api/opt/today5")
def opt_today5(_=Depends(auth)):
    """18 Nov 2026: today's 5-minute bars + RSI(14) of every ATM CE/PE from the last intraday scan (for "how did today's signals do")."""
    return dict(at=_OPTSCAN.get("last"), items=_OPT_TODAY)


@app.get("/api/opt/scan")
def opt_scan_get(_=Depends(auth)):
    try:
        return json.load(open(os.path.join(DATA, "optscan_intra.json")))
    except Exception:  # noqa: BLE001
        return dict(at=None, items={})


@app.post("/api/opt/scan")
def opt_scan_now(_=Depends(auth)):
    if _OPTSCAN["running"]:
        return dict(ok=True, note="already running")
    threading.Thread(target=opt_intra_scan, daemon=True).start()
    return dict(ok=True, note="started; takes about 3 minutes")


_OPTL = {}


@app.get("/api/opt/ltp")
def opt_ltp(symbol: str, expiry: str, strike: float, _=Depends(auth)):
    """18 Nov 2026: live last price of the CE and PE (Angel, real time) for the in-app live option chart; cached 3 s."""
    sym = re.sub(r"[^A-Z0-9&\-]", "", symbol.upper())[:20]; key = (sym, expiry, strike); c = _OPTL.get(key)
    if c and time.time() - c[0] < 3:
        return c[1]
    out = {}
    for typ in ("CE", "PE"):
        tk = broker.opt_token(sym, date.fromisoformat(expiry), strike, typ)
        if tk:
            try:
                out[typ] = broker.ltp_ex("NFO", tk[1], tk[0])
            except Exception as ex:  # noqa: BLE001
                out[typ + "_error"] = str(ex)[:80]
    out["at"] = ist_now().strftime("%H:%M:%S"); _OPTL[key] = (time.time(), out)
    return out


_VWAP = {}


@app.get("/api/vwap")
def vwap(syms: str, _=Depends(auth)):
    """18 Nov 2026: today's session VWAP for NSE stocks (Angel 5-minute candles): last price vs VWAP and when it last crossed
    above. Entry GUIDE with PCR (Amritpal: "if price trades above VWAP in the shorter time frame, that's the entry"). Untested."""
    # 15 Dec 2026: up to 40 candle calls in one request took 60 s+ and competed with the option trader / Turtle for Angel's rate limit
    # ("Access denied because of exceeding access rate"). Now at most 8 new fetches a call, cached 5 minutes; the rest come back as
    # pending and the app asks again a few seconds later.
    out = {}; fetched = 0
    for sym in [re.sub(r"[^A-Z0-9&\-]", "", x.upper())[:20] for x in syms.split(",") if x][:40]:
        c = _VWAP.get(sym)
        if c and time.time() - c[0] < 300:
            out[sym] = c[1]; continue
        if fetched >= 8:
            out[sym] = dict(pending=True); continue
        fetched += 1
        try:
            _, t = broker._ts(sym)
            B = broker.candles_int("NSE", t["token"], "FIVE_MINUTE", 4)
        except Exception as ex:  # noqa: BLE001
            out[sym] = dict(error=str(ex)[:80]); continue
        if not B:
            continue
        day = B[-1][0][:10]; S = [x for x in B if x[0][:10] == day]
        pv = vv = 0.0; above_since = None; vw = None
        for x in S:
            tp = (x[2] + x[3] + x[4]) / 3; pv += tp * x[5]; vv += x[5]
            vw = pv / vv if vv else x[4]
            if x[4] > vw:
                above_since = above_since or x[0][11:16]
            else:
                above_since = None
        r = dict(day=day, vwap=round(vw, 2) if vw else None, ltp=S[-1][4], above=bool(vw and S[-1][4] > vw), since=above_since, at=S[-1][0][11:16])
        _VWAP[sym] = (time.time(), r); out[sym] = r
    return out


@app.get("/api/opt/candles")
def opt_candles(symbol: str, expiry: str, strike: float, type: str, interval: str = "15", _=Depends(auth)):
    if interval not in OPT_IV or type not in ("CE", "PE") or not re.match(r"^\d{4}-\d{2}-\d{2}$", expiry):
        raise HTTPException(400, "interval 1/5/15/60, type CE/PE, expiry YYYY-MM-DD")
    sym = re.sub(r"[^A-Z0-9&\-]", "", symbol.upper())[:20]
    key = (sym, expiry, strike, type, interval); c = _OPTC.get(key)
    if c and time.time() - c[0] < (20 if interval in ("1", "5") else 60):
        return c[1]
    tk = broker.opt_token(sym, date.fromisoformat(expiry), strike, type)
    if not tk:
        raise HTTPException(404, f"{sym} {expiry} {strike:g} {type} not found in Angel's contract list")
    iv, days = OPT_IV[interval]
    try:
        B = broker.candles_int("NFO", tk[0], iv, days)
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"Angel candles failed: {str(ex)[:120]}")
    if not B:
        raise HTTPException(404, "no candles yet for this contract")
    ts = [int(datetime.fromisoformat(x[0]).timestamp()) + 19800 for x in B]    # IST shown as chart time
    cl = [x[4] for x in B]; sig, top = prem_systems(cl, [x[2] for x in B])
    out = dict(symbol=sym, tsym=tk[1], interval=interval, t=ts, o=[x[1] for x in B], h=[x[2] for x in B], l=[x[3] for x in B], c=cl,
               v=[x[5] for x in B], signals=sig, top=top)
    _OPTC[key] = (time.time(), out)
    return out


# ------------------------------------------------------------------ portfolio vs market, day by day (17 Nov 2026)
# Day % = sum(shares x (close - previous close)) / sum(shares x previous close) over the holdings, so cash and new money
# don't distort it (the usual "day's change %"). India = all Angel holdings vs Nifty 50; US = "Your moomoo holdings" vs S&P 500.
# Each day's row is recorded at the close with that day's holdings (DATA/perf_daily.json); days before recording started are
# estimated with today's holdings and marked est.
def _closes(y, rng="3mo", ttl=3600):
    k = (y, rng); c = _HIST.get(k)
    if c and time.time() - c[0] < ttl:
        return c[1]
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(y)}", params=dict(interval="1d", range=rng),
                     headers={"User-Agent": "Mozilla/5.0 (Trend Desk personal app)"}, timeout=15)
    r.raise_for_status(); res = r.json()["chart"]["result"][0]; cl = res["indicators"]["quote"][0]["close"]
    d = dict(t=[datetime.fromtimestamp(ts, timezone.utc).date().isoformat() for ts, x in zip(res["timestamp"], cl) if x is not None],
             c=[round(x, 4) for x in cl if x is not None])
    _HIST[k] = (time.time(), d)
    return d


def _perf_holdings(mk):
    if mk == "IN":
        acc = account_cached(30)
        return {h["symbol"]: h["qty"] for h in acc["holdings"] if h["qty"] > 0}
    return {s_: w["qty"] for s_, w in us_watch_load(mk).items() if w.get("qty")}


def perf_series(mk, H, ttl=600):
    I = _closes("^NSEI" if mk == "IN" else WMK[mk]["idx"], "3mo", ttl)
    M, miss = {}, []
    for sym in H:
        try:
            d = _closes(sym + ".NS" if mk == "IN" else ysym_of(sym, mk), "3mo", ttl); M[sym] = dict(zip(d["t"], d["c"]))
        except Exception:  # noqa: BLE001
            miss.append(sym)
    rows = []
    for i in range(1, len(I["t"])):
        d0, d1 = I["t"][i - 1], I["t"][i]; num = den = val = 0.0
        for sym, q in H.items():
            m = M.get(sym) or {}
            if d1 in m and d0 in m:
                num += q * (m[d1] - m[d0]); den += q * m[d0]; val += q * m[d1]
        if den:
            rows.append(dict(d=d1, p=round(num / den * 100, 2), i=round((I["c"][i] / I["c"][i - 1] - 1) * 100, 2), v=round(val, 2)))
    return rows, miss


def perf_load():
    try:
        return json.load(open(os.path.join(DATA, "perf_daily.json")))
    except Exception:  # noqa: BLE001
        return {}


def perf_record(mk):
    try:
        H = _perf_holdings(mk)
        if not H:
            return None
        rows, miss = perf_series(mk, H, ttl=0)
        if not rows:
            return None
        P = perf_load(); last = rows[-1]; P.setdefault(mk, {})[last["d"]] = dict(p=last["p"], i=last["i"], v=last["v"], n=len(H) - len(miss))
        json.dump(P, open(os.path.join(DATA, "perf_daily.json"), "w"), indent=1)
        log("perf_record", mk=mk, **last)
        return last
    except Exception as ex:  # noqa: BLE001
        log("perf_record_error", mk=mk, error=str(ex)[:160])
        return None


@app.get("/api/perf/daily")
def perf_daily(mk: str = "IN", _=Depends(auth)):
    mk = mk.upper() if mk.upper() in ("US", "ASX") else "IN"
    H = _perf_holdings(mk)
    rows, miss = perf_series(mk, H) if H else ([], [])
    rec = perf_load().get(mk, {})
    for r in rows:
        x = rec.get(r["d"])
        if x:
            r.update(p=x["p"], i=x["i"], v=x.get("v", r["v"]), est=False)
        else:
            r["est"] = True
    last = rows[-1]["d"] if rows else None
    today = (ist_now() if mk == "IN" else mk_now(mk)).date().isoformat()
    if rows and last == today and not rec.get(last):
        rows[-1]["live"] = True; rows[-1]["est"] = False            # today so far, with today's holdings
    def comp(R):
        a = b = 1.0
        for r in R:
            a *= 1 + r["p"] / 100; b *= 1 + r["i"] / 100
        return dict(p=round((a - 1) * 100, 2), i=round((b - 1) * 100, 2), n=len(R))
    return dict(mk=mk, index="Nifty 50" if mk == "IN" else WMK[mk]["idx_name"], rows=rows, missing=miss, n=len(H), recorded_since=min(rec) if rec else None,
                d5=comp(rows[-5:]), d20=comp(rows[-20:]), all=comp(rows))


class USOrder(BaseModel):
    id: str
    qty: int
    confirm: str = ""


@app.get("/api/us/plan")
def us_plan_api(_=Depends(auth)):
    try:
        return us_plan()
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"couldn't build the US plan: {str(ex)[:200]}")


def _wait(oid, secs=20):
    o = moomoo.order(oid); t0 = time.time()
    while o["status"] not in ("FILLED_ALL", "CANCELLED_ALL", "CANCELLED_PART", "FAILED", "DELETED", "DISABLED") and time.time() - t0 < secs:
        time.sleep(2); o = moomoo.order(oid)
    return o


def _us_stop(sym, qty, stop):
    try:
        return moomoo.place(sym, "SELL", qty, "STOP", stop, aux=stop, tif="GTC")
    except Exception as ex:  # noqa: BLE001
        alert("stop_missing", sym, f"US {sym}: moomoo refused the protective stop at {stop:.2f} ({str(ex)[:120]}). "
              "The server will sell at the next check if the price is at or below it.", key=f"usstop:{sym}:{et_now().date()}")
        return None


@app.post("/api/us/order")
def us_order(body: USOrder, _=Depends(auth)):
    _MMC.pop("usplan", None)                      # an order always re-checks with fresh moomoo prices
    P = us_plan(); t = et_now()
    if P["note"]:
        raise HTTPException(400, P["note"])
    done = [r for r in today_log() if r.get("kind") in ("us_order", "us_dry")]
    if len(done) >= US_MAX_ORDERS_DAY:
        raise HTTPException(429, f"daily limit of {US_MAX_ORDERS_DAY} US orders reached")
    row = next((r for r in P["buys"] if r["id"] == body.id), None); ex = next((r for r in P["sells"] if r["id"] == body.id), None)
    if not row and not ex:
        raise HTTPException(404, "not in the current US plan (the signal may have gone)")
    if not us_open(t):
        raise HTTPException(400, "the US market is closed; send between 15:45 and 15:58 New York time")
    if row:
        if row["skip"]:
            raise HTTPException(400, row["skip"])
        if body.qty < 1 or body.qty > row["qty"]:
            raise HTTPException(400, f"quantity must be 1..{row['qty']}")
        if body.qty * row["limit"] > min(P["slot"] * 1.05, moomoo.us_cash()):
            raise HTTPException(400, "order value above the slot size or your USD cash")
        side, sym, qty = "BUY", row["symbol"], body.qty
    else:
        if body.qty < 1 or body.qty > ex["qty"]:
            raise HTTPException(400, f"this system holds {ex['qty']}")
        side, sym, qty = "SELL", ex["symbol"], body.qty
    if body.confirm.strip().upper() != f"{side} {qty} {sym}".upper():
        raise HTTPException(400, f'confirm must be "{side} {qty} {sym}"')
    rec = dict(id=body.id, symbol=sym, side=side, qty=qty, env=moomoo.env_name, et=t.isoformat(timespec="seconds"))
    if not is_live():
        log("us_dry", **rec, price=row["limit"] if row else ex["price"])
        return dict(ok=True, mode="DRY RUN", sent=False, env=moomoo.env_name, side=side, qty=qty, symbol=sym,
                    price=row["limit"] if row else ex["price"], stop=row["stop"] if row else None,
                    msg="Dry run: nothing sent. Switch Live orders on to send to moomoo" + (" (paper account)." if moomoo.env_name == "SIMULATE" else "."))
    J = us_journal()
    try:
        if side == "BUY":
            oid = moomoo.place(sym, "BUY", qty, "NORMAL", row["limit"])
            log("us_order", order_id=oid, price=row["limit"], **rec)
            o = _wait(oid)
            if o["dealt"] > 0:
                fill = o["avg"] or row["price"]; st = round(fill - 3 * (rsi2_prep()["stocks"][sym]["atr14"]), 2)
                sid = _us_stop(sym, o["dealt"], st)
                J["pos"][sym] = dict(qty=o["dealt"], entry=fill, stop=st, stop_id=sid, date=t.date().isoformat(), buy_id=oid, state="open")
                msg = f"Bought {o['dealt']:g} {sym} at {fill:.2f} on moomoo ({moomoo.env_name.lower()}). Stop {st:.2f} placed (GTC)." if sid else \
                      f"Bought {o['dealt']:g} {sym} at {fill:.2f}. moomoo refused the stop order; the server watches {st:.2f} instead."
            else:
                J["pos"][sym] = dict(qty=qty, entry=row["limit"], stop=row["stop"], stop_id=None, date=t.date().isoformat(), buy_id=oid, state="pending")
                msg = f"Buy order {oid} placed ({o['status']}); the server adds the stop when it fills."
        else:
            p = J["pos"][sym]
            if p.get("stop_id"):
                moomoo.cancel(p["stop_id"])
            oid = moomoo.place(sym, "SELL", qty, "MARKET", ex["price"] or p["entry"]); log("us_order", order_id=oid, **rec)
            o = _wait(oid)
            if o["dealt"] > 0:
                _us_close(J, sym, o["avg"] or ex["price"], o["dealt"], ex["why"])
                msg = f"Sold {o['dealt']:g} {sym} at {o['avg'] or ex['price']:.2f}."
            else:
                p["state"] = "exiting"; p["sell_id"] = oid; msg = f"Sell order {oid} placed ({o['status']}); the server records the fill."
            if sym in J["pos"] and p.get("state") != "exiting":      # partly sold: protect the rest
                p["stop_id"] = _us_stop(sym, p["qty"], p["stop"])
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        log("us_order_error", error=str(e)[:300], **rec); save_us_journal(J)
        raise HTTPException(502, f"moomoo rejected {side} {sym}: {str(e)[:200]}")
    save_us_journal(J)
    return dict(ok=True, mode="LIVE", sent=True, env=moomoo.env_name, order_id=oid, msg=msg)


def _us_close(J, sym, px, qty, why):
    p = J["pos"][sym]; q = min(qty, p["qty"]); pnl = q * (px - p["entry"]); J["realized"] = J.get("realized", 0.0) + pnl; p["qty"] -= q
    J.setdefault("closed", []).append(dict(sym=sym, entry=p["entry"], exit=round(px, 2), qty=q, pnl=round(pnl, 2), why=why,
                                           opened=p["date"], closed=et_now().date().isoformat()))
    if p["qty"] <= 1e-9:
        del J["pos"][sym]
    log("us_exit", symbol=sym, qty=q, price=px, pnl=round(pnl, 2), why=why)


def us_sync():
    """Pending buys -> add the stop; stopped-out or sold positions -> close in the journal; missing broker stop -> sell if hit;
    near the close -> alert sell signals. Runs from the server loop during US hours."""
    if not (moomoo.enabled and moomoo.trade_on):
        return
    J = us_journal()
    if not J["pos"]:
        return
    t = et_now(); held = moomoo.us_positions(); changed = False
    for sym, p in list(J["pos"].items()):
        if p.get("state") == "pending":
            o = moomoo.order(p["buy_id"])
            if o["dealt"] > 0:
                fill = o["avg"] or p["entry"]; st = round(fill - (p["entry"] - p["stop"]), 2)
                p.update(qty=o["dealt"], entry=fill, stop=st, state="open", stop_id=_us_stop(sym, o["dealt"], st)); changed = True
                alert("filled", sym, f"US {sym}: bought {o['dealt']:g} at {fill:.2f}; stop {st:.2f}.", key=f"usfill:{sym}:{p['buy_id']}")
            elif o["status"] in ("CANCELLED_ALL", "FAILED", "DELETED", "DISABLED"):
                del J["pos"][sym]; changed = True
            continue
        if p.get("state") == "exiting" and p.get("sell_id"):
            o = moomoo.order(p["sell_id"])
            if o["dealt"] > 0:
                _us_close(J, sym, o["avg"], o["dealt"], "sold"); changed = True
            continue
        have = held.get(sym, 0)
        if have >= p["qty"] - 1e-9 and p.get("gone_seen"):
            p.pop("gone_seen", None); changed = True
        if have < p["qty"] - 1e-9:      # stop filled at moomoo (or sold outside the app)
            o = moomoo.order(p["stop_id"]) if p.get("stop_id") else dict(avg=0, status="", dealt=0)
            # 19 Nov 2026 (the Angel overnight false alarm): close only if the stop order really dealt, or the shares are still
            # missing on a second check at least 20 minutes later (a positions blip must not close a trade)
            if not (o.get("dealt") or 0) > 0:
                if not p.get("gone_seen"):
                    p["gone_seen"] = time.time(); changed = True; continue
                if time.time() - p["gone_seen"] < 1200:
                    continue
            px = o["avg"] or p["stop"]; _us_close(J, sym, px, p["qty"] - have, "stop" if p.get("stop_id") else "sold outside the app"); changed = True
            alert("stop", sym, f"US {sym}: stop filled at {px:.2f}.", key=f"usstophit:{sym}:{p['date']}")
            continue
        if not p.get("stop_id") and us_open(t):
            q = moomoo.snapshot([sym]).get(sym)
            if q and q["last"] <= p["stop"]:
                oid = moomoo.place(sym, "SELL", p["qty"], "MARKET", q["last"]); o = _wait(oid)
                if o["dealt"] > 0:
                    _us_close(J, sym, o["avg"] or q["last"], o["dealt"], "stop (server check)"); changed = True
                    alert("stop", sym, f"US {sym}: sold {o['dealt']:g} at the stop check, {o['avg'] or q['last']:.2f}.", key=f"usstopsrv:{sym}:{t.date()}")
    if changed:
        save_us_journal(J)
    if t.weekday() < 5 and (15, 35) <= (t.hour, t.minute) <= (15, 55):
        try:
            for r in us_plan()["sells"]:
                if r["sell"]:
                    alert("exit", r["symbol"], f"US {r['symbol']}: sell signal ({r['why']}). Send the sell from the app before 15:58 New York.",
                          key=f"usexit:{r['symbol']}:{t.date()}")
        except Exception as ex:  # noqa: BLE001
            log("us_alert_error", error=str(ex)[:200])


def _warm_loop():
    """16 Dec 2026: every 20 s, keep the page copies (plan, terminal, live P&L) warm while the app is open. Right after a (re)start the
    plan, terminal and live P&L are computed once, so the first page view after an update doesn't wait ~11 s."""
    time.sleep(5)
    for k, f in (("plan", None), ("terminal", _terminal), ("live_pnl", _live_pnl)):
        try:
            if f is None:
                _PLANC["busy"] = True; _plan_refresh()
            else:
                swr(k, f, fresh=0, maxage=0)
        except Exception as ex:  # noqa: BLE001
            log("warm_error", key=k, error=str(ex)[:120])
    while True:
        try:
            swr_warm()
        except Exception as ex:  # noqa: BLE001
            log("warm_error", error=str(ex)[:120])
        time.sleep(20)


def _loop():
    while True:
        _HB["loop"] = time.time()
        try:
            t = ist_now()
            # 26 Nov 2026: keep the Angel account read warm while the app is in use (opened in the last 15 minutes), so the next
            # page view doesn't wait for Angel
            if time.time() - _HB.get("plan_seen", 0) < 900 and time.time() - _acc["t"] > 60:
                try:
                    account_cached(60)
                except Exception as ex:  # noqa: BLE001
                    log("warm_error", error=str(ex)[:120])
            if t.weekday() < 5 and (9, 0) <= (t.hour, t.minute) <= (16, 0) and any(not k.startswith("_") for k in journal()):
                sync()
            if t.weekday() < 5 and (8, 40) <= (t.hour, t.minute) <= (9, 10) and (last_trail() or {}).get("day") != t.date().isoformat() \
                    and any(not k.startswith("_") for k in journal()):
                trail()
            if t.weekday() < 5 and (8, 45) <= (t.hour, t.minute) <= (9, 12) and add_levels_load().get("day") != t.date().isoformat() \
                    and any(not k.startswith("_") for k in journal()):
                add_levels()
            if ((21, 45) <= (t.hour, t.minute) <= (22, 30) or (8, 30) <= (t.hour, t.minute) <= (8, 50)) and t.weekday() < 6 \
                    and t.minute % 10 < 2:
                exit_alerts()
            if t.weekday() < 5 and MORNING_FROM <= (t.hour, t.minute) <= (MORNING_UNTIL[0], MORNING_UNTIL[1] + 2):
                morning_check(force=(t.hour, t.minute) > MORNING_UNTIL)
            if t.weekday() < 5 and market_open(t):
                dcup_alerts()
                if t.minute % 10 < 2:
                    near_stop_alerts(t)
            if t.minute % 10 < 2:
                pie_alerts()
                condor_alerts()
            if us_open(et_now()) or (et_now().weekday() < 5 and et_now().hour == 16 and et_now().minute < 15):
                us_sync()
            if us_open(et_now()) and t.minute % 10 < 2:
                us_watch_check()
            if (us_open(et_now()) or (et_now().weekday() < 5 and (16, 0) <= (et_now().hour, et_now().minute) <= (17, 0))) and t.minute % 10 < 2:
                us_fill_sync()
            if t.minute % 10 < 2 and t.weekday() < 5 and (9, 15) <= (t.hour, t.minute) <= (20, 0):
                in_fill_sync()
            if t.minute % 10 < 2 and t.weekday() < 5 and (9, 20) <= (t.hour, t.minute) <= (15, 30):
                tl_check("NSE"); tl_scan_alerts({"NSE"})
            if t.weekday() < 5 and (15, 45) <= (t.hour, t.minute) <= (16, 30) and _HB.get("tl_eod_nse") != t.date():
                _HB["tl_eod_nse"] = t.date(); tl_check("NSE", eod=True)
            if us_open(et_now()) and t.minute % 10 < 2:
                tl_check("US"); tl_scan_alerts({"US"})
            if t.minute % 10 < 2 and t.weekday() < 5:
                tl_scan_alerts({"W"})
            _et = et_now()
            if _et.weekday() < 5 and (16, 10) <= (_et.hour, _et.minute) <= (16, 40) and _HB.get("tl_eod_us") != _et.date():
                _HB["tl_eod_us"] = _et.date(); tl_check("US", eod=True)
            _sy = mk_now("ASX")
            if mkt_open("ASX") and t.minute % 10 < 2:
                us_watch_check(mk="ASX")
            if _sy.weekday() < 5 and (16, 20) <= (_sy.hour, _sy.minute) <= (16, 50) and _HB.get("asx_eod") != _sy.date():
                _HB["asx_eod"] = _sy.date(); us_watch_eod(_sy, mk="ASX"); perf_record("ASX")
            # 19 Nov 2026: the ~440-call option chart scan no longer runs in market hours (it took Angel's rate limit away from the
            # live 5-minute option trader, whose checks then took 9 minutes); once after the close instead
            if t.weekday() < 5 and (15, 36) <= (t.hour, t.minute) <= (16, 30) and not _OPTSCAN["running"] \
                    and time.time() - _OPTSCAN.get("last", 0) > 3 * 3600:
                threading.Thread(target=opt_intra_scan, daemon=True).start()
            if t.weekday() < 5 and (23, 40) <= (t.hour, t.minute) <= (23, 58) and _HB.get("fo_mcx") != t.date():
                _HB["fo_mcx"] = t.date(); fo_check()
            if t.weekday() < 5 and (15, 40) <= (t.hour, t.minute) <= (16, 30) and _HB.get("fo_nfo") != t.date():
                _HB["fo_nfo"] = t.date(); fo_check()
            if t.weekday() < 5 and (15, 50) <= (t.hour, t.minute) <= (16, 40) and _HB.get("health") != t.date():
                _HB["health"] = t.date(); health_push()
            for _hc in ((10, 30), (13, 30)):              # 16 Dec 2026 (Amritpal: "this should be routine check in live market")
                if t.weekday() < 5 and _hc <= (t.hour, t.minute) <= (_hc[0], _hc[1] + 20) and _HB.get(f"hc{_hc[0]}") != t.date():
                    _HB[f"hc{_hc[0]}"] = t.date(); threading.Thread(target=health_push, kwargs=dict(intraday=True), daemon=True).start()
            if t.weekday() < 5 and (15, 40) <= (t.hour, t.minute) <= (16, 30) and _HB.get("perf_in") != t.date():
                _HB["perf_in"] = t.date(); perf_record("IN")
            if _et.weekday() < 5 and (16, 10) <= (_et.hour, _et.minute) <= (16, 40) and _HB.get("perf_us") != _et.date():
                _HB["perf_us"] = _et.date(); perf_record("US")
            if _et.weekday() < 5 and (16, 10) <= (_et.hour, _et.minute) <= (16, 40) and _HB.get("usw_eod") != _et.date():
                _HB["usw_eod"] = _et.date(); us_watch_eod(_et)
        except Exception as ex:  # noqa: BLE001
            log("loop_error", error=str(ex)[:200])
        time.sleep(120)



# ------------------------------------------------------------------ alerts (11 Nov 2026)
# Every important event (stop hit, buy filled, sold, sell signal, stop raised, stop not placed) is written to
# DATA/alerts.json for the app's bell, pushed to the phones that turned on notifications (Web Push, VAPID keys made on
# this server and kept in DATA/vapid.json), and sent to WhatsApp / Telegram if those keys are in the server's env.
def _alerts_path():
    return os.path.join(DATA, "alerts.json")


def alerts_load():
    try:
        return json.load(open(_alerts_path()))
    except Exception:  # noqa: BLE001
        return dict(items=[], seen=[], subs=[])


def alert(kind, symbol, text, key=None, mk=None):
    """Record and send once (key = de-duplication key, e.g. 'exit:TCS:2026-11-10'). mk = market tab for the app's bell."""
    A = alerts_load(); key = key or f"{kind}:{symbol}:{datetime.now(timezone.utc).isoformat(timespec='minutes')}"
    if key in A.get("seen", []):
        return False
    item = dict(id=key, t=datetime.now(timezone.utc).isoformat(timespec="seconds"), kind=kind, symbol=symbol, text=text)
    if mk:
        item["mk"] = mk
    A.setdefault("items", []).append(item); A["items"] = A["items"][-1000:]
    A.setdefault("seen", []).append(key); A["seen"] = A["seen"][-1000:]
    json.dump(A, open(_alerts_path(), "w")); log("alert", akind=kind, symbol=symbol, text=text)
    try:                      # 27 Nov 2026 (forward test of the alerts): a permanent, never-trimmed record of every alert sent
        with open(os.path.join(DATA, "alerts_log.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(item) + "\n")
    except Exception:  # noqa: BLE001
        pass
    threading.Thread(target=_send_alert, args=(item, list(A.get("subs", []))), daemon=True).start()
    return True


def _vapid():
    p = os.path.join(DATA, "vapid.json")
    if os.path.exists(p):
        return json.load(open(p))
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import serialization
    import base64
    k = ec.generate_private_key(ec.SECP256R1())
    priv = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    pub = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    v = dict(private_pem=priv, public=base64.urlsafe_b64encode(pub).decode().rstrip("="))
    json.dump(v, open(p, "w")); os.chmod(p, 0o600)
    return v


def _send_alert(item, subs):
    body = json.dumps(dict(title=f"Trend Desk · {item['symbol']}" if item.get("symbol") else "Trend Desk", body=item["text"], tag=item["id"]))
    dead = []
    if subs:
        try:
            from pywebpush import webpush, WebPushException
            from py_vapid import Vapid
            v = _vapid(); vv = Vapid.from_pem(v["private_pem"].encode())
            for sb in subs:
                try:
                    webpush(subscription_info=sb, data=body, vapid_private_key=vv, vapid_claims=dict(sub="mailto:alerts@trenddesk.app"), ttl=86400)
                except WebPushException as ex:  # noqa: PERF203
                    if getattr(ex, "response", None) is not None and ex.response.status_code in (404, 410):
                        dead.append(sb.get("endpoint"))
                    log("push_error", error=str(ex)[:160])
        except Exception as ex:  # noqa: BLE001
            log("push_error", error=str(ex)[:160])
    if dead:
        A = alerts_load(); A["subs"] = [x for x in A.get("subs", []) if x.get("endpoint") not in dead]; json.dump(A, open(_alerts_path(), "w"))
    try:
        import importlib.util as _iu         # tools/notify.py, loaded by path so it never shadows another "notify" module
        sp = _iu.spec_from_file_location("td_notify", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "notify.py"))
        nm = _iu.module_from_spec(sp); sp.loader.exec_module(nm); whatsapp, telegram = nm.whatsapp, nm.telegram
        txt = f"Trend Desk · {item['symbol']}: {item['text']}" if item.get("symbol") else item["text"]
        whatsapp(txt) or telegram(txt)
    except Exception:  # noqa: BLE001
        pass


def exit_alerts():
    """Evening / morning: the plan's sell signals for stocks you hold, once per stock per scan date."""
    try:
        P = plan(); acc = account_cached(600); held = {h["symbol"]: h["qty"] for h in acc.get("holdings", []) if h["qty"] > 0}
    except Exception:  # noqa: BLE001
        return
    J = journal()
    for e in (P.get("exits") or []) + adopted_exits(J, held):
        sym = e.get("symbol")
        if sym in J and J[sym].get("system") and e.get("system") and J[sym]["system"] != e.get("system"):
            continue                                   # an exit for a different system than the one holding it
        if e.get("system") == "Factor rotation" and (J.get(sym) or {}).get("system") != "Factor rotation":
            continue                                   # 13 Dec 2026: only the ETF units the app bought for Factor rotation
        if held.get(sym, 0) > 0:
            alert("exit", sym, f"Sell signal ({e.get('system') or 'system'}): {e.get('why') or 'exit rule met'}. Sell {held[sym]} at the next open.",
                  key=f"exit:{sym}:{P.get('asof')}")


_DCUP = {"t": 0, "f": 0}
DCUP_DAYS = 5             # watch a breakout candle for this many sessions after its breakout day (the tested window)
TAKE_BUF = 0.001          # alert at the breakout candle's high + 0.1% (the tested buy-stop)


def _bo_high(sym, day):
    """The breakout day's high from Angel's daily candles (cached per symbol and day)."""
    try:
        for d_, o_, h_, l_, c_ in broker.daily_candles(sym, days=20):
            if d_ == day:
                return float(h_)
    except Exception as ex:  # noqa: BLE001
        log("takeout_candle", symbol=sym, error=str(ex)[:120])
    return None


def near_stop_alerts(t=None):
    """14 Dec 2026 (Amritpal: "How would I know that any of my buying or selling asset is that much far from a SL"): India market
    hours, every 10 minutes - an alert once a day when a held position of a system trades within 3% of its stop (the GTT level), the
    same rule the US / ASX watch already uses. Read from the journal and Angel's holdings; alerts only, nothing is sold."""
    t = t or ist_now(); day = t.date().isoformat()
    try:
        H = {h["symbol"]: h for h in account_cached(120)["holdings"] if (h.get("qty") or 0) > 0}
    except Exception as ex:  # noqa: BLE001
        log("near_stop_error", error=str(ex)[:120]); return 0
    n = 0
    for sym, e in journal().items():
        if sym.startswith("_") or e.get("state") != "open":
            continue
        h = H.get(sym); lv = e.get("gtt_trigger") or e.get("stop")
        if not h or not lv or not h.get("ltp"):
            continue
        px = float(h["ltp"]); lv = float(lv); d = (px / lv - 1) * 100
        if 0 < d <= 3:
            n += alert("exit", sym, f"{sym}: {px:.2f}, {d:.1f}% above its stop {lv:.2f} ({e.get('system') or 'system'}). The GTT on Angel sells there if it is hit.",
                       key=f"near:{sym}:{day}", mk="NSE") or 0
    return n


def dcup_alerts(force=False, check=True):
    """23 Nov 2026 (Amritpal: "alert me when a daily cup close breakout price is taken out" -> after the take-out test,
    claude/breakout-candle-takeout-test.md: "give me alerts when the high is taken out"). Breakout candles from the nightly scans -
    day cup closes (ath.json day_close), flag / pennant / rectangle breakouts (flags.json), bottom-pattern breakouts (patterns.json),
    tight-base breakouts (trend_scan.json bases) - go on a watch list with trigger = the breakout day's high + 0.1%. In market hours,
    every 5 minutes, one alert when the live price trades above it (once per stock per breakout). Watched DCUP_DAYS sessions; dropped
    if the price falls under the pattern's stop / cup high. Tested 2016-26: waiting for the take-out beat buying the next open and
    breakouts never taken out were weak; same-day exits lost money and a stop just under the breakout candle's low halved returns."""
    import numpy as np
    t = ist_now()
    if not force and (t.weekday() >= 5 or not market_open(t) or time.time() - _DCUP["t"] < 300):
        return
    _DCUP["t"] = time.time()
    wp = os.path.join(DATA, "dcup_watch.json")
    try:
        W = json.load(open(wp))
    except Exception:  # noqa: BLE001
        W = {}
    base = PLAN_URL.rsplit("/", 1)[0]
    if time.time() - _DCUP["f"] > 1800 or force:                    # refresh the list from the nightly scans every 30 minutes
        _DCUP["f"] = time.time(); new = []
        def get(f):
            try:
                return requests.get(f"{base}/{f}", timeout=30).json()
            except Exception as ex:  # noqa: BLE001
                log("takeout_fetch", file=f, error=str(ex)[:120]); return {}
        for r in get("ath.json").get("day_close") or []:
            if r.get("high_p") and not str(r["symbol"]).endswith(".BO"):
                new.append(dict(symbol=r["symbol"], period=r["period"], src="Day cup close", hi=float(r["high_p"]), floor=float(r.get("old_ath") or 0)))
        for r in get("flags.json").get("rows") or []:
            if r.get("status") == "breakout" and (r.get("kind") or "stock") == "stock" and r.get("bo_date"):
                new.append(dict(symbol=r["symbol"], period=r["bo_date"], src=f"{r.get('shape') or 'Flag'} breakout", hi=None, floor=float(r.get("stop") or 0)))
        for r in get("patterns.json").get("rows") or []:
            if r.get("status") == "breakout" and (r.get("kind") or "stock") == "stock" and r.get("signal_date"):
                nm = {"DB": "W bottom", "TW": "Tilted W", "TB": "Triple bottom", "IHS": "Inverse H&S"}.get(r.get("typ"), "Bottom")
                new.append(dict(symbol=r["symbol"], period=r["signal_date"], src=f"{nm} breakout", hi=None, floor=float(r.get("sl") or r.get("stop") or 0)))
        for r in get("trend_scan.json").get("bases") or []:
            if str(r.get("status", "")).startswith("BREAKOUT") and r.get("breakout_date"):
                new.append(dict(symbol=r["symbol"], period=r["breakout_date"], src="Tight base breakout", hi=None, floor=float(r.get("stop") or 0)))
        for x in new:
            k = f"{x['symbol']}:{x['period']}"
            if k in W:
                continue
            try:
                if int(np.busday_count(x["period"], t.date().isoformat())) > DCUP_DAYS:
                    continue
            except Exception:  # noqa: BLE001
                pass
            hi = x["hi"] if x["hi"] else _bo_high(x["symbol"], x["period"])
            if not hi:
                continue
            W[k] = dict(symbol=x["symbol"], period=x["period"], src=x["src"], high=hi, trigger=round(hi * (1 + TAKE_BUF), 2), cup=x["floor"],
                        added=t.date().isoformat())
    today = t.date()
    for k in list(W):
        try:
            age = int(np.busday_count(W[k]["period"], today.isoformat()))
        except Exception:  # noqa: BLE001
            age = 0
        if age > DCUP_DAYS or W[k].get("done"):
            W.pop(k)
    live = [x for x in W.values() if not x.get("done")]
    if live and check:
        try:
            Q = broker.quotes(sorted({x["symbol"] for x in live}))
        except Exception as ex:  # noqa: BLE001
            log("dcup_quotes", error=str(ex)[:160]); Q = {}
        for x in live:
            q = Q.get(x["symbol"]) or {}; ltp = q.get("ltp") or 0
            if not ltp:
                continue
            if x.get("cup") and ltp < x["cup"]:
                x["done"] = "failed"; continue
            if ltp > x["trigger"]:
                src = x.get("src") or "Day cup close"
                alert("dcup", x["symbol"], f"{src} high taken out: {ltp:,.2f} is above the {x['period']} breakout candle high {x.get('high', x['trigger']):,.2f} "
                      f"(+0.1% = {x['trigger']:,.2f}). Tested: better than buying blind; use the system's own stop, not the candle low. Check the chart.",
                      key=f"dcup:{x['symbol']}:{x['period']}", mk="NSE")
                x["done"] = "alerted"; x["at"] = t.isoformat(timespec="minutes"); x["ltp"] = ltp
    json.dump(W, open(wp, "w"))


@app.get("/api/takeout")
def takeout_list(_=Depends(auth)):
    """23 Nov 2026 (Amritpal: "a provision to send the order"): the breakout-candle watch list for the app. Each row can be added
    to My picks with trigger = high + 0.1% and the pattern's own stop; from there Send places a GTT buy-stop on Angel (fills only
    if the high is taken out) or, if already above, a capped limit - the normal order path with all its checks."""
    try:
        dcup_alerts(force=True, check=False)
    except Exception as ex:  # noqa: BLE001
        log("takeout_list", error=str(ex)[:160])
    try:
        W = json.load(open(os.path.join(DATA, "dcup_watch.json")))
    except Exception:  # noqa: BLE001
        W = {}
    my = mypicks()
    rows = [dict(x, picked=x["symbol"] in my) for x in W.values() if x.get("done") != "failed"]
    return dict(rows=sorted(rows, key=lambda x: (x.get("done") != "alerted", x["period"]), reverse=False), days=DCUP_DAYS, buf=TAKE_BUF)


_PIES = {"t": 0}


def pie_alerts():
    """Trading 212 pies (US): one alert when a month-end decision changes what a pie should hold."""
    if time.time() - _PIES["t"] < 3600:
        return
    _PIES["t"] = time.time()
    try:
        d = requests.get(PLAN_URL.rsplit("/", 1)[0] + "/us/pies.json", timeout=30).json()
    except Exception:  # noqa: BLE001
        return
    for p in d.get("pies") or []:
        if p.get("changed"):
            now = ", ".join(f"{x['ticker']} {x['pct']:g}%" for x in p.get("hold") or [])
            was = ", ".join(f"{x['ticker']} {x['pct']:g}%" for x in p.get("before") or [])
            alert("pie", "", f"Trading 212 · {p.get('title')}: now hold {now}" + (f" (was {was})" if was else "") + ". Rebalance at the next US session.",
                  key=f"pie:{p.get('key')}:{p.get('decided')}")


class PushSub(BaseModel):
    subscription: dict


@app.get("/api/alerts")
def alerts_list(mk: str = "", _=Depends(auth)):
    """Newest first. mk = NSE / US / ...: only that market's alerts (17 Nov 2026: busy markets - trend-line alerts - pushed
    a quieter market's alerts out of the last 50)."""
    A = alerts_load(); L = list(reversed(A.get("items", [])))
    if mk:
        L = [x for x in L if (("US" if (x.get("text", "").startswith("US ") or x.get("kind") == "pie") else (x.get("mk") or "NSE")) == mk)]
        return dict(items=L[:50], push=len(A.get("subs", [])))
    # 5 Dec 2026 (Amritpal: "No coindcx notifications" in the bell): the newest 50 overall let busy India alerts push the quieter markets
    # out. The bell now gets every alert of the last 7 days (at most 400), and at least the newest 20 of each market even if older.
    cut = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds"); mko = lambda x: "CRYPTO" if (x.get("mk") == "CRYPTO" or "crypto" in str(x.get("kind") or "")) else (x.get("mk") or "NSE")  # noqa: E731
    keep, per = [], {}
    for x in L:
        m = mko(x); per[m] = per.get(m, 0) + 1
        if (str(x.get("t") or "") >= cut and len(keep) < 400) or per[m] <= 20:
            keep.append(x)
    return dict(items=keep, push=len(A.get("subs", [])))


# 27 Nov 2026 (Amritpal: "whatever notifications or alerts have been generated till date ... categorise them and tell me how they
# worked"): every stored alert (last 1,000) sorted into categories; for India stock alerts that predict a direction, the price move
# after the alert from Angel daily candles: close of the alert day -> 1, 5 and 10 sessions later, signed so + = moved the way the
# alert pointed. Built in the background (Angel allows ~3 candle calls a second), cached 6 hours.
AL_CATS = [  # (category, expected direction: +1 up, -1 down, 0 = information only, test)
    ("Trend line touch (support)", 1, lambda x: x["kind"] == "setup" and "rising trend line" in x["text"] and "resistance" not in x["text"]),
    ("Support level (swing low)", 1, lambda x: x["kind"] == "setup" and "Support level" in x["text"]),
    ("Resistance line / level", -1, lambda x: x["kind"] == "setup" and ("resistance line" in x["text"] or "Resistance level" in x["text"])),
    ("Iron condor setup", 0, lambda x: x["kind"] == "setup" and str(x.get("id", "")).startswith("condor:")),
    ("Trend line broken", -1, lambda x: x["kind"] == "exit" and "Trend line broken" in x["text"]),
    ("Daily cup high taken out", 1, lambda x: x["kind"] == "dcup"),
    ("Sell signal (system exit)", -1, lambda x: x["kind"] == "exit" and "sell signal" in x["text"].lower()),
    ("Near the stop (within 3%)", -1, lambda x: x["kind"] == "exit" and "within 3% of the stop" in x["text"]),
    ("F&O exit / expiry", 0, lambda x: x["kind"] == "exit" and ("exit signal" in x["text"] or "days to expiry" in x["text"])),
    ("Stop hit / missing stop", 0, lambda x: x["kind"] in ("stop", "nostop", "stop_missing")),
    ("Buy filled", 0, lambda x: x["kind"] == "filled"),
    ("Sold / stop raised", 0, lambda x: x["kind"] in ("sold", "raised") or (x["kind"] == "exit" and x["text"].startswith(("Sold", "US ")) and "sold" in x["text"])),
    ("Bots (auto, Top Bottom, option trader, Turtle, moomoo)", 0, lambda x: x["kind"] in ("auto", "tb", "opt_trader", "turtle_mcx", "mm_tb")),
    ("Morning check / margin / info", 0, lambda x: x["kind"] in ("morning", "margin", "info", "pie", "setup")),
]
_ALR = {"t": 0.0, "d": None, "busy": False}


def _al_cat(x):
    for nm, dirn, f in AL_CATS:
        try:
            if f(x):
                return nm, dirn
        except Exception:  # noqa: BLE001
            pass
    return ("Other", 0)


def _al_review_build():
    try:
        A = alerts_load(); seen = set(); items = []
        try:                  # the permanent record first (27 Nov 2026), then the app's last-1,000 list
            for ln in open(os.path.join(DATA, "alerts_log.jsonl"), encoding="utf-8"):
                try:
                    x = json.loads(ln)
                except Exception:  # noqa: BLE001
                    continue
                if x.get("id") not in seen:
                    seen.add(x.get("id")); items.append(x)
        except FileNotFoundError:
            pass
        items += [x for x in A.get("items", []) if x.get("id") not in seen]
        items = [x for x in items if x.get("kind") != "test"]
        cats = {}; cand = {}
        for x in items:
            nm, dirn = _al_cat(x)
            c = cats.setdefault(nm, dict(category=nm, direction=dirn, n=0, first=x["t"][:10], last=x["t"][:10], symbols=set(), measured=[]))
            c["n"] += 1; c["first"] = min(c["first"], x["t"][:10]); c["last"] = max(c["last"], x["t"][:10]); c["symbols"].add(x.get("symbol") or "")
            if dirn and alMk_(x) == "NSE" and x.get("symbol") and " (index)" not in x.get("text", ""):
                cand.setdefault(x["symbol"], []).append((x, nm, dirn))
        ist = lambda t: (datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=5, minutes=30)))).date().isoformat()  # noqa: E731
        # 11 Dec 2026 (Amritpal: "Analysis is taking long"): one shared per-day price cache, progress for the app, and a stop after 5
        # failed reads in a row (overnight Angel often refuses history calls; each refusal was retried 4 times - 150 stocks took 20+ min)
        todo = list(cand.items())[:150]; _ALR.update(done=0, todo=len(todo)); fails = 0; skipped = 0
        for sym, L in todo:
            _ALR["done"] += 1
            if fails >= 5:
                skipped += 1; continue
            try:
                C = _daily(sym, 120); fails = 0
            except Exception:  # noqa: BLE001
                fails += 1; skipped += 1
                continue
            D = [c[0] for c in C]
            for x, nm, dirn in L:
                d = ist(x["t"]); i = next((k for k, dd in enumerate(D) if dd >= d), None)
                if i is None:
                    continue
                c0 = C[i][4]; mv = {}
                for h in (1, 5, 10):
                    if i + h < len(C):
                        mv[h] = round(dirn * (C[i + h][4] / c0 - 1) * 100, 2)
                j = min(i + 10, len(C) - 1)      # 11 Dec 2026: what the app needs to chart each alert (close on the day, close 10 sessions on)
                cats[nm]["measured"].append(dict(symbol=sym, date=d, c0=c0, d_end=C[j][0], c_end=C[j][4], dir=dirn, text=str(x.get("text") or "")[:160],
                                                 **{f"d{h}": v for h, v in mv.items()}))
        out = []
        for c in cats.values():
            M = c.pop("measured"); c["symbols"] = len(c["symbols"] - {""})
            for h in (1, 5, 10):
                v = [m[f"d{h}"] for m in M if f"d{h}" in m]
                c[f"n{h}"] = len(v); c[f"avg{h}"] = round(sum(v) / len(v), 2) if v else None; c[f"hit{h}"] = round(sum(1 for z in v if z > 0) / len(v) * 100) if v else None
            c["examples"] = sorted(M, key=lambda m: m["date"], reverse=True)[:80]
            out.append(c)
        out.sort(key=lambda c: (c["direction"] == 0, -c["n"]))
        _ALR.update(t=time.time() - (5.5 * 3600 if skipped else 0),     # a partial build is rebuilt after 30 minutes
                    d=dict(built=ist_now().isoformat(timespec="minutes"), total=len(items), since=min((x["t"][:10] for x in items), default=None), categories=out,
                           note=(f"Prices for {skipped} of {len(todo)} stocks couldn't be read from Angel just now (it often refuses history overnight); "
                                 "those alerts are counted but not measured - open this again after 09:00 IST.") if skipped else None))
    except Exception as ex:  # noqa: BLE001
        log("alert_review_error", error=str(ex)[:200])
    finally:
        _ALR["busy"] = False


def alMk_(x):
    return "US" if (str(x.get("text", "")).startswith("US ") or x.get("kind") == "pie") else (x.get("mk") or "NSE")


def _daily(sym, days):
    """daily candles, read from Angel once a day per stock (shared by the alert review and the system-trades chart)"""
    today = ist_now().date().isoformat(); hit = _SC.get(sym)
    if not hit or hit[0] != today or (hit[1] and hit[1][0][0] > (ist_now().date() - timedelta(days=days - 10)).isoformat()):
        _SC[sym] = (today, broker.daily_candles(sym, days=days))
    return _SC[sym][1]


@app.get("/api/alerts/review")
def alerts_review(fresh: int = 0, _=Depends(auth)):
    if (fresh or _ALR["d"] is None or time.time() - _ALR["t"] > 6 * 3600) and not _ALR["busy"]:
        _ALR["busy"] = True; threading.Thread(target=_al_review_build, daemon=True).start()
    return dict(ready=_ALR["d"] is not None, building=_ALR["busy"], done=_ALR.get("done", 0), todo=_ALR.get("todo", 0), **(_ALR["d"] or {}))


@app.get("/api/push/key")
def push_key(_=Depends(auth)):
    return dict(key=_vapid()["public"])


@app.post("/api/push/subscribe")
def push_subscribe(body: PushSub, _=Depends(auth)):
    sb = body.subscription
    if not sb.get("endpoint"):
        raise HTTPException(400, "no endpoint")
    A = alerts_load(); A["subs"] = [x for x in A.get("subs", []) if x.get("endpoint") != sb["endpoint"]] + [sb]
    json.dump(A, open(_alerts_path(), "w"))
    return dict(ok=True, devices=len(A["subs"]))


@app.post("/api/push/test")
def push_test(_=Depends(auth)):
    alert("test", "", "Test alert: notifications are working.")
    return dict(ok=True)

# ------------------------------------------------------------------ research jobs (10 Nov 2026): ORB on Angel 1-minute history
_rj = {}


def research_job():
    if "j" not in _rj:
        import research
        _rj["j"] = research.Job(broker, DATA, log=lambda ev, **kw: log(ev, **kw))
    return _rj["j"]


@app.get("/api/research/orb")
def research_status(_=Depends(auth)):
    return research_job().status()


@app.post("/api/research/orb")
def research_start(_=Depends(auth)):
    return dict(started=research_job().start(), **research_job().status())


# 18 Nov 2026: backtest of the 5-minute ATM option RSI-60 basket (opt_bt.py) - runs once, outside market hours
_obt = {}


def optbt_job():
    if "j" not in _obt:
        import opt_bt

        def rows():
            if ENV.get("PLAN_FILE"):
                return json.load(open(os.path.join(os.path.dirname(ENV["PLAN_FILE"]), "optscan.json"))).get("rows") or []
            return requests.get(PLAN_URL.rsplit("/", 1)[0] + "/optscan.json", timeout=30).json().get("rows") or []
        def pcr():
            return requests.get(PLAN_URL.rsplit("/", 1)[0] + "/pcr_hist.json", timeout=30).json()
        _obt["j"] = opt_bt.OptBT(broker, DATA, rows, log=lambda ev, **kw: log(ev, **kw), pcr_fn=pcr)
    return _obt["j"]


@app.get("/api/research/optbt")
def optbt_status(_=Depends(auth)):
    return optbt_job().status()


# ------------------------------------------------------------------ 5-minute option trader (18 Nov 2026): paper always, live on request
_otr = {}


def _otr_busy():
    try:
        import opt_trader
        return opt_trader.BUSY.is_set()
    except Exception:  # noqa: BLE001
        return False


def otr_job():
    if "j" not in _otr:
        import opt_trader

        def rows():
            if ENV.get("PLAN_FILE"):
                return json.load(open(os.path.join(os.path.dirname(ENV["PLAN_FILE"]), "optscan.json"))).get("rows") or []
            return requests.get(PLAN_URL.rsplit("/", 1)[0] + "/optscan.json", timeout=30).json().get("rows") or []

        def pcr():
            return requests.get(PLAN_URL.rsplit("/", 1)[0] + "/pcr.json", timeout=30).json()
        _otr["j"] = opt_trader.OptTrader(broker, DATA, rows, pcr, log=lambda ev, **kw: log(ev, **kw),
                                         alert=lambda text, key=None: alert("opt_trader", "OPTIONS", text, key=key, mk="NSE"))
    return _otr["j"]


_tmcx = {}


def tmcx_job():
    """19 Nov 2026: Turtle 20/10 on MCX futures (tools/live_server/turtle_mcx.py). Dry run unless switched to LIVE."""
    if "j" not in _tmcx:
        import turtle_mcx
        _tmcx["j"] = turtle_mcx.TurtleMCX(broker, DATA, log=lambda ev, **kw: log(ev, **kw),
                                          alert=lambda text, key=None: alert("turtle_mcx", "MCX", text, key=key, mk="NSE"))
    return _tmcx["j"]


class TArm(BaseModel):
    name: str
    lots: int = 1
    on: bool = True
    mult: float = 0.0


@app.get("/api/turtle/mcx")
def tmcx_status(_=Depends(auth)):
    return tmcx_job().status()


@app.post("/api/turtle/mcx/arm")
def tmcx_arm(body: TArm, _=Depends(auth)):
    nm = re.sub(r"[^A-Z0-9]", "", body.name.upper().replace("MCX:", ""))[:20]
    if not nm or not (1 <= body.lots <= 20):
        raise HTTPException(400, "name and 1-20 lots")
    tmcx_job().arm(nm, body.lots, body.on, body.mult); log("turtle_mcx_arm", name=nm, lots=body.lots, on=body.on)
    try:                         # 3 Dec 2026: always remember the armed markets, so the Auto switch can bring them back
        A_ = {k: dict(lots=v.get("lots", 1), mult=v.get("mult")) for k, v in (tmcx_job().status().get("armed") or {}).items() if not v.get("auto")}
        if A_:
            c = auto_cfg(); c["turtle_last"] = A_; _auto_save(c)
    except Exception:  # noqa: BLE001
        pass
    return dict(ok=True)


class TAuto(BaseModel):
    on: bool | None = None
    capital: float | None = None
    risk_pct: float | None = None
    max_open: int | None = None
    password: str = ""
    confirm: str = ""


@app.post("/api/turtle/mcx/auto")
def tmcx_auto(body: TAuto, request: Request, _=Depends(auth)):
    """3 Dec 2026 Turtle auto-pick: on / off and its sizing. Turning it ON needs the app password + typing AUTO."""
    if body.on:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "AUTO":
            raise HTTPException(400, "type AUTO to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    if body.risk_pct is not None and not 0.1 <= body.risk_pct <= 2:
        raise HTTPException(400, "risk per trade 0.1-2%")
    if body.max_open is not None and not 1 <= body.max_open <= 6:
        raise HTTPException(400, "max open 1-6")
    if body.capital is not None and not 1e5 <= body.capital <= 1e8:
        raise HTTPException(400, "capital Rs 1 L - Rs 10 Cr")
    tmcx_job().set_auto(body.on, capital=body.capital, risk_pct=body.risk_pct, max_open=body.max_open)
    log("turtle_mcx_auto", on=body.on, capital=body.capital, risk_pct=body.risk_pct, max_open=body.max_open)
    return tmcx_job().status()


@app.post("/api/turtle/mcx/mode")
def tmcx_mode(body: Mode, request: Request, _=Depends(auth)):
    """dry run by default; LIVE (real MCX orders on Angel) needs the app password + typing LIVE."""
    if body.live:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "LIVE":
            raise HTTPException(400, "type LIVE to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    tmcx_job().set_live(body.live); log("turtle_mcx_mode", live=body.live)
    return dict(ok=True, live=bool(body.live))


# ------------------------------------------------------------------ Nifty expiry-day straddle (4 Dec 2026): paper always, live on request
_strd = {}


def strd_job(name="NIFTY"):
    """4 Dec 2026: one instance per underlying - NIFTY (NSE, Tuesday) and SENSEX (BSE, Thursday; paper until tested)."""
    name = str(name or "NIFTY").upper()
    if name not in ("NIFTY", "SENSEX"):
        raise HTTPException(400, "name must be NIFTY or SENSEX")
    if name not in _strd:
        import expiry_straddle
        _strd[name] = expiry_straddle.ExpiryStraddle(broker, DATA, log=lambda ev, **kw: log(ev, **kw), name=name,
                                                     alert=lambda text, key=None: alert("straddle", "OPTIONS", text, key=key, mk="NSE"))
        # 19 Dec 2026 (Amritpal: "straddle trade with pledged margin, no condition on cash"): the expiry straddle is intraday, so its room
        # is the pledge budget alone (cash + your pledge % of the pledge margin, less margin in use) - the SEBI cash half does not hold it.
        _strd[name].room_fn = lambda: (lambda r: max(0.0, r["by_pledge"] - r["used"]))(fo_room())
    return _strd[name]


STRD_NAMES = ("NIFTY", "SENSEX")


@app.get("/api/straddle")
def strd_status(name: str = "NIFTY", _=Depends(auth)):
    return strd_job(name).status()


@app.post("/api/straddle/mode")
def strd_mode(body: Mode, request: Request, name: str = "NIFTY", _=Depends(auth)):
    """paper is always on; LIVE (real sells on Angel on expiry days) needs the app password + typing LIVE. Off is one tap."""
    if body.live:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "LIVE":
            raise HTTPException(400, "type LIVE to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    strd_job(name).set_live(body.live); log("straddle_mode", name=name, live=body.live)
    return dict(ok=True, live=bool(body.live))


class StrdCfg(BaseModel):
    lots: int | None = None
    rule: str | None = None
    password: str = ""


@app.post("/api/straddle/cfg")
def strd_cfg(body: StrdCfg, request: Request, name: str = "NIFTY", _=Depends(auth)):
    """lots (1-10) and which book LIVE follows (course / be). More lots needs the app password. Applies from the next entry."""
    if body.lots is not None and body.lots > strd_job(name).c["lots"]:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "more lots needs your app password")
    try:
        return dict(ok=True, cfg=strd_job(name).set_cfg(lots=body.lots, rule=body.rule))
    except ValueError as ex:
        raise HTTPException(400, str(ex))


@app.post("/api/straddle/stop")
def strd_stop(name: str = "NIFTY", _=Depends(auth)):
    strd_job(name).stop_today(); return strd_job(name).status()


@app.post("/api/straddle/flat")
def strd_flat(name: str = "NIFTY", _=Depends(auth)):
    strd_job(name).flat_all(); return strd_job(name).status()


# ------------------------------------------------------------------ Nifty put momentum (19 Dec 2026): paper always, live on request
_putmom = []


def putmom_job():
    """19 Dec 2026 (Amritpal: "Put it for 1 lac live and paper too"): the 09:20 Rs 62.5 put, bought when it is up 50%, stop 50% under the
    buy, sold 09:25 next trading day (put_mom.py)."""
    if not _putmom:
        import put_mom
        _putmom.append(put_mom.PutMomentum(broker, DATA, log=lambda ev, **kw: log(ev, **kw),
                                           alert=lambda text, key=None: alert("putmom", "OPTIONS", text, key=key, mk="NSE")))
    return _putmom[0]


@app.get("/api/putmom")
def putmom_status(_=Depends(auth)):
    return putmom_job().status()


@app.post("/api/putmom/mode")
def putmom_mode(body: Mode, request: Request, _=Depends(auth)):
    """paper is always on; LIVE (real option buys on Angel) needs the app password + typing LIVE. Off is one tap."""
    if body.live:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "LIVE":
            raise HTTPException(400, "type LIVE to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    putmom_job().set_live(body.live); log("putmom_mode", live=body.live)
    return dict(ok=True, live=bool(body.live))


@app.post("/api/putmom/cfg")
def putmom_cfg(body: StrdCfg, request: Request, _=Depends(auth)):
    """lots (1-5; Rs 1 lakh set aside a lot). More lots needs the app password. Applies from the next buy."""
    if body.lots is not None and body.lots > putmom_job().c["lots"]:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "more lots needs your app password")
    try:
        return dict(ok=True, cfg=putmom_job().set_cfg(lots=body.lots))
    except ValueError as ex:
        raise HTTPException(400, str(ex))


@app.post("/api/putmom/stop")
def putmom_stop(_=Depends(auth)):
    putmom_job().stop_today(); return putmom_job().status()


@app.post("/api/putmom/flat")
def putmom_flat(_=Depends(auth)):
    putmom_job().flat_all(); return putmom_job().status()


# ------------------------------------------------------------------ monthly iron condors (4 Dec 2026): paper always, live on request
_condor = []


def condor_job():
    """4 Dec 2026: Nifty + Bank Nifty monthly condors, 42-48 days out, TP 50% / stop 2x credit / exit at 21 days (condor_bot.py)."""
    if not _condor:
        import condor_bot
        _condor.append(condor_bot.CondorBot(broker, DATA, log=lambda ev, **kw: log(ev, **kw),
                                            alert=lambda text, key=None: alert("condor", "OPTIONS", text, key=key, mk="NSE")))
        _condor[0].room_fn = lambda: fo_room()["room"]
    return _condor[0]


@app.get("/api/condor")
def condor_status(_=Depends(auth)):
    return condor_job().status()


@app.post("/api/condor/mode")
def condor_mode(body: Mode, request: Request, _=Depends(auth)):
    """paper is always on; LIVE (real orders on Angel) needs the app password + typing LIVE. Off is one tap."""
    if body.live:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "LIVE":
            raise HTTPException(400, "type LIVE to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    condor_job().set_live(body.live); log("condor_mode", live=body.live)
    return dict(ok=True, live=bool(body.live))


class CondorCfg(BaseModel):
    name: str
    on: bool | None = None
    lots: int | None = None
    risk_rs: float | None = None
    live: bool | None = None          # 16 Dec 2026: per-book live tick (new books start off); turning it on needs the app password
    password: str = ""


@app.post("/api/condor/cfg")
def condor_cfg(body: CondorCfg, request: Request, _=Depends(auth)):
    """per index: on/off for new condors and lots (1-10). More lots needs the app password. Applies to the next entry."""
    J = condor_job(); nm = body.name.upper()
    if (body.lots is not None and nm in J.c and body.lots > J.c[nm]["lots"]) or (body.risk_rs is not None and body.risk_rs > J.risk_rs) \
            or (body.live and nm in J.c and not J.c[nm].get("live")):
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "more lots, more risk or live orders need your app password")
    try:
        if body.risk_rs is not None:
            J.set_risk(body.risk_rs)
        return dict(ok=True, cfg=J.set_cfg(nm, on=body.on, lots=body.lots, live=body.live), risk_rs=J.risk_rs)
    except ValueError as ex:
        raise HTTPException(400, str(ex))


class CondorDeploy(BaseModel):
    id: str
    password: str = ""


@app.post("/api/condor/deploy")
def condor_deploy(body: CondorDeploy, request: Request, _=Depends(auth)):
    """4 Dec 2026: place an open (paper) condor on Angel now - real orders, so the app password is needed."""
    ip = request.client.host if request.client else "?"
    n, t0 = FAILS.get(ip, (0, 0))
    if n >= 5 and time.time() - t0 < 900:
        raise HTTPException(429, "too many attempts, wait 15 minutes")
    if not check_pw(body.password):
        FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    try:
        condor_job().deploy(body.id); log("condor_deploy", id=body.id)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    return condor_job().status()


@app.get("/api/condor/adoptable")
def condor_adoptable(_=Depends(auth)):
    """7 Dec 2026: condors / Nifty put spreads on Angel that no bot record manages (read only)."""
    try:
        return dict(rows=condor_job().adoptable())
    except Exception as ex:  # noqa: BLE001
        raise HTTPException(502, f"Angel positions not available: {str(ex)[:120]}")


class CondorAdopt(BaseModel):
    key: str
    password: str = ""


@app.post("/api/condor/adopt")
def condor_adopt(body: CondorAdopt, request: Request, _=Depends(auth)):
    """7 Dec 2026 (Amritpal: condors already on Angel managed too -> "Yes"): the bot takes over a hand-placed condor / put spread with the
    same exits (50% profit, 2x-credit stop for condors, 21 days to expiry) and closes it on Angel. Real orders later: app password."""
    ip = request.client.host if request.client else "?"
    n, t0 = FAILS.get(ip, (0, 0))
    if n >= 5 and time.time() - t0 < 900:
        raise HTTPException(429, "too many attempts, wait 15 minutes")
    if not check_pw(body.password):
        FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    try:
        p = condor_job().adopt(body.key)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    return dict(ok=True, id=p["id"], msg=f"{p['label']} {p['expiry']}: managed from now (credit {p['credit']:g}, {p['qty']} qty).")


@app.post("/api/condor/skip")
def condor_skip(id: str, _=Depends(auth)):
    condor_job().skip_live(id); return condor_job().status()


class CondorAsk(BaseModel):
    on: bool


@app.post("/api/condor/ask")
def condor_ask(body: CondorAsk, _=Depends(auth)):
    return dict(ok=True, ask=condor_job().set_ask(body.on))


@app.post("/api/condor/flat")
def condor_flat(name: str | None = None, _=Depends(auth)):
    condor_job().flat_all(name=name.upper() if name else None); return condor_job().status()


@app.get("/api/opt/trader")
def otr_status(_=Depends(auth)):
    return otr_job().status()


@app.get("/api/public/opt_paper")
def otr_paper_public(_p=Depends(pub_auth)):
    """26 Nov 2026 (paper Rs 20 L portfolio, tools/paper20.py): the option trader's PAPER result per day only - trades, paper P&L (Rs, at
    the lots set), wins. No live fills, no account data. Readable without login so the nightly GitHub job can use it."""
    D = otr_job().status().get("history") or {}
    try:
        import opt_trader as _ot
        allD = {}
        for line in open(otr_job().hp):
            try:
                h = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            d = allD.setdefault(h["day"], dict(day=h["day"], n=0, pnl=0, wins=0))
            d["n"] += 1; d["pnl"] += h.get("pnl") or 0; d["wins"] += (h.get("pnl") or 0) > 0
        days = sorted(allD.values(), key=lambda x: x["day"])
        lots = (getattr(_ot, "CFG", {}) or {}).get("lots")
    except Exception:  # noqa: BLE001
        days = [dict(day=x["day"], n=x["n"], pnl=x["pnl"], wins=x["wins"]) for x in D.get("by_day") or []]; lots = None
    return dict(days=days, lots=lots)


EDGE_FILE = os.path.join(DATA, "edge_paper.json")


@app.post("/api/public/edge_paper")
async def edge_paper_in(request: Request, _p=Depends(pub_auth)):
    """15 Dec 2026: Edge Scout paper books, posted by the job in his private research repo and kept on this server only.
    Paper only - nothing here places orders."""
    raw = await request.body()
    if len(raw) > 3_000_000:
        raise HTTPException(413, "too big")
    try:
        d = json.loads(raw); assert isinstance(d, dict) and isinstance(d.get("books"), list)
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "bad paper book")
    tmp = EDGE_FILE + ".tmp"; json.dump(d, open(tmp, "w")); os.replace(tmp, EDGE_FILE)
    log("edge_paper", asof=d.get("asof"), books=[(b.get("key"), b.get("ret_pct")) for b in d["books"]])
    return dict(ok=True)


@app.get("/api/edge/paper")
def edge_paper_out(_=Depends(auth)):
    try:
        return json.load(open(EDGE_FILE))
    except Exception:  # noqa: BLE001
        return dict(books=[], waiting=True)


@app.get("/api/public/opt_spread")
def otr_spread_public(_p=Depends(pub_auth)):
    """2 Dec 2026: the option trader's measured bid-ask spreads (every 5 min, last 10 days) per underlying - median / quartiles as % of
    the premium, the median premium, and how often the live liquidity check passed. Market quotes only, no account data."""
    import statistics as st
    d = otr_job().dir
    try:
        S = json.load(open(os.path.join(d, "opt_spread.json")))
    except Exception:  # noqa: BLE001
        S = {}
    try:
        L = json.load(open(os.path.join(d, "opt_liq.json")))
    except Exception:  # noqa: BLE001
        L = {}
    try:
        W = json.load(open(os.path.join(d, "opt_liqwhy.json")))
    except Exception:  # noqa: BLE001
        W = {}
    out = []
    for k, days in S.items():
        v = sorted(x[1] for dd in days.values() for x in dd); pr = [x[2] for dd in days.values() for x in dd]
        if len(v) < 4:
            continue
        q = st.quantiles(v, n=4); lv = sorted((L.get(k) or {}).items())[-10:]
        wy = {}
        for _, c in sorted((W.get(k) or {}).items())[-10:]:
            for kk, vv in c.items():
                wy[kk] = wy.get(kk, 0) + vv
        tw = sum(wy.values())
        ok, n = sum(x[0] for _, x in lv), sum(x[1] for _, x in lv)
        out.append(dict(symbol=k, n=len(v), days=len(days), med=round(st.median(v), 2), p25=round(q[0], 2), p75=round(q[2], 2),
                        under1=round(sum(x <= 1 for x in v) / len(v) * 100), under15=round(sum(x <= 1.5 for x in v) / len(v) * 100),
                        under2=round(sum(x <= 2 for x in v) / len(v) * 100), prem=round(st.median(pr), 2), pass_pct=round(ok / n * 100) if n else None,
                        why={kk: round(vv / tw * 100) for kk, vv in sorted(wy.items(), key=lambda z: -z[1])} if tw else None))
    return dict(rows=sorted(out, key=lambda r: r["med"]))


@app.post("/api/opt/trader/mode")
def otr_mode(body: Mode, request: Request, _=Depends(auth)):
    """paper is always on; LIVE (real orders on Angel) needs the app password + typing LIVE. Turning it off is one tap."""
    if body.live:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.confirm.strip().upper() != "LIVE":
            raise HTTPException(400, "type LIVE to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    otr_job().set_live(body.live); log("opt_trader_mode", live=body.live)
    return dict(ok=True, live=bool(body.live))


class OtrCfg(BaseModel):
    lots: int | None = None
    day_loss: float | None = None
    max_open: int | None = None
    password: str = ""


@app.post("/api/opt/trader/cfg")
def otr_cfg(body: OtrCfg, request: Request, _=Depends(auth)):
    """25 Nov 2026 (Amritpal: "lots and SL should be user defined"): lots per trade (1-10), daily stop in Rs (1,000-2,00,000) and max
    trades open (1-10). Anything that RAISES risk (more lots, a bigger daily stop, more open) needs the app password; lowering is one tap.
    Applies to new entries; open trades keep their size and stops."""
    import opt_trader as _ot
    cur = {k: _ot.CFG[k] for k in ("lots", "day_loss", "max_open")}
    up = any(v is not None and v > cur[k] for k, v in (("lots", body.lots), ("day_loss", body.day_loss), ("max_open", body.max_open)))
    if up:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "raising lots, the daily stop or open trades needs your app password")
    try:
        new = otr_job().set_cfg(lots=body.lots, day_loss=body.day_loss, max_open=body.max_open)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    return dict(ok=True, cfg=new)


@app.post("/api/opt/trader/stop")
def otr_stop(_=Depends(auth)):
    otr_job().stop_today(); return dict(ok=True)


@app.post("/api/opt/trader/flat")
def otr_flat(_=Depends(auth)):
    otr_job().flat_all(); return dict(ok=True)


_nind = {}


def nind_job():
    if "j" not in _nind:
        import nse_industry
        _nind["j"] = nse_industry.NseIndustry(DATA, log=lambda ev, **kw: log(ev, **kw))
    return _nind["j"]


@app.get("/api/nse_industry")
def nse_industry_map():
    """20 Nov 2026: NSE's official industry classification per symbol (public NSE data, no account data) for the nightly scan."""
    j = nind_job(); return dict(**j.status(), rows=j.st.get("rows") or {})


@app.post("/api/nse_industry/refresh")
def nse_industry_refresh(_=Depends(auth)):
    return dict(started=nind_job().start(), **nind_job().status())


@app.get("/api/research/optbt/summary")
def optbt_summary():
    """backtest statistics only (no positions, no account data) - readable without the app password so results can be checked
    from GitHub Actions."""
    st = optbt_job().status(); r = st.get("results") or {}
    return dict(state=st.get("state"), progress=st.get("progress"), running=st.get("running"), built=r.get("built"),
                results={k: v for k, v in r.items() if k not in ("method", "built")})


# 27 Nov 2026: arbitrage pilot (NSE vs BSE, synthetic vs future) - arb_bt.py, once, outside market hours
_arb = {}


def arb_job():
    if "j" not in _arb:
        import arb_bt
        _arb["j"] = arb_bt.ArbBT(broker, DATA, log=lambda ev, **kw: log(ev, **kw))
    return _arb["j"]


@app.get("/api/research/arb/summary")
def arb_summary():
    """pilot statistics only (no account data) - readable without the password so it can be checked from GitHub Actions."""
    st = arb_job().status(); r = st.get("results") or {}
    return dict(state=st.get("state"), progress=st.get("progress"), running=st.get("running"), built=r.get("built"), window=r.get("window"),
                nse_bse=r.get("nse_bse"), synthetic=r.get("synthetic"))


@app.post("/api/research/optbt")
def optbt_start(_=Depends(auth)):
    return dict(started=optbt_job().start(), **{k: v for k, v in optbt_job().status().items() if k != "results"})


# 29 Nov 2026: Bank Nifty / Nifty Top Bottom replayed on Angel 1-minute index bars, as the live bot trades (tb_min_bt.py) - once
_tbm = {}


def tbmin_job():
    if "j" not in _tbm:
        import tb_min_bt
        _tbm["j"] = tb_min_bt.TbMinBT(broker, DATA, log=lambda ev, **kw: log(ev, **kw))
    return _tbm["j"]


_TENAM = {"t": 0, "d": None}


@app.get("/api/research/tenam/summary")
def tenam_summary():
    """3 Dec 2026: the 10:00 green/red Nifty test (research.ten_am) on the stored 1-minute history - statistics only, no account data."""
    if _TENAM["d"] is None or time.time() - _TENAM["t"] > 6 * 3600:
        import research
        d = os.path.join(DATA, "research")
        _TENAM.update(t=time.time(), d=dict(NIFTY=research.ten_am(d, "NIFTY", 1.0), TREND75=research.trend75(d, "NIFTY", 1.0)))
    return _TENAM["d"]


@app.get("/api/research/tbmin/summary")
def tbmin_summary():
    """backtest statistics only (no account data) - readable without the password so it can be checked from GitHub Actions."""
    st = tbmin_job().status()
    return dict(state=st.get("state"), progress=st.get("progress"), running=st.get("running"), fetched=st.get("fetched"), results=st.get("results"))


# 29 Nov 2026: MCX Top Bottom replayed on Angel 1-minute bars of the live contracts, same parameters as the live bots (tb_mcx_min.py)
_tbx = {}


def tbmcx_job():
    if "j" not in _tbx:
        import tb_mcx_min
        _tbx["j"] = tb_mcx_min.TbMcxMin(broker, DATA, log=lambda ev, **kw: log(ev, **kw))
    return _tbx["j"]


@app.get("/api/research/tbmcx/summary")
def tbmcx_summary():
    """backtest statistics only (no account data) - readable without the password so it can be checked from GitHub Actions."""
    st = tbmcx_job().status()
    return dict(state=st.get("state"), progress=st.get("progress"), running=st.get("running"), fetched=st.get("fetched"), results=st.get("results"))


# 29 Nov 2026: Top Bottom on BTC / ETH with CoinDCX futures prices - paper books always, LIVE per coin (crypto_tb.py)
_ctb = {}


def ctb_job():
    if "j" not in _ctb:
        import crypto_tb
        _ctb["j"] = crypto_tb.CryptoTB(DATA, log=lambda ev, **kw: log(ev, **kw),
                                       alert=lambda text, key=None: alert("crypto_tb", "CRYPTO", text, key=key, mk="CRYPTO"))
    return _ctb["j"]


@app.get("/api/crypto_tb")
def ctb_status(_=Depends(auth)):
    return ctb_job().status()


@app.get("/api/public/crypto_tb")
def ctb_public(_p=Depends(pub_auth)):
    """paper books only (levels, paper trades, paper P&L) - no keys, no CoinDCX account data - so a GitHub job can check the trial."""
    st = ctb_job().status()
    return dict(start=st["start"], last_run=st["last_run"], last_error=st["last_error"], coins=st["coins"], notes=[n for n in st["notes"] if "LIVE" not in n])


class CtbLive(BaseModel):
    coin: str
    live: bool
    book: str | None = None
    inr: int | None = None
    lev: int | None = None
    password: str = ""
    confirm: str = ""


@app.post("/api/crypto_tb/live")
def ctb_live(body: CtbLive, request: Request, _=Depends(auth)):
    """LIVE on CoinDCX for one coin. Turning ON, or raising the size / leverage, needs the app password + typing LIVE; OFF is one tap."""
    coin = body.coin.upper()
    if coin not in ("BTC", "ETH"):
        raise HTTPException(400, "coin BTC or ETH")
    cur = (ctb_job().st.get("live") or {}).get(coin) or {}
    up = body.live or (body.inr or 0) > cur.get("inr", 0) or (body.lev or 0) > cur.get("lev", 1)
    if up:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.live and body.confirm.strip().upper() != "LIVE":
            raise HTTPException(400, "type LIVE to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    if body.live:
        own = _crypto_live_owner(coin)
        if own and own.split(" (")[0] != "Top Bottom":
            raise HTTPException(409, f"{own} is already LIVE on {coin}. CoinDCX holds one position per coin - turn {own} off for {coin} first.")
    try:
        c = ctb_job().set_live(coin, body.live, book=body.book, inr=body.inr, lev=body.lev)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    log("crypto_tb_live", coin=coin, on=body.live, book=c.get("book"), inr=c.get("inr"), lev=c.get("lev"))
    try:
        ac = auto_cfg(); cs = [tuple(x) for x in (ac.get("crypto_set") if "crypto_set" in ac else _crypto_set_now())]
        cs = [x for x in cs if x != ("ctb", coin)] + ([("ctb", coin)] if body.live else []); ac["crypto_set"] = cs; _auto_save(ac)
    except Exception:  # noqa: BLE001
        pass
    return dict(ok=True, cfg=c)


# 29 Nov 2026: UT Bot paper book on BTC / ETH (4-hour, key 4.5, ATR 7, both sides, candle stop) with CoinDCX prices (crypto_ut.py)
_cut = {}


def cut_job():
    if "j" not in _cut:
        import crypto_ut
        _cut["j"] = crypto_ut.CryptoUT(DATA, log=lambda ev, **kw: log(ev, **kw),
                                       alert=lambda text, key=None: alert("crypto_ut", "CRYPTO", text, key=key, mk="CRYPTO"))
    return _cut["j"]


@app.get("/api/crypto_ut")
def cut_status(_=Depends(auth)):
    return cut_job().status()


@app.get("/api/public/crypto_ut")
def cut_public(_p=Depends(pub_auth)):
    """paper book only - no keys, no account data - so a GitHub job can check it."""
    return cut_job().status()


# 29 Nov 2026: Kalman Breakout Bands paper book, buy only, BTC / ETH daily, CoinDCX prices (crypto_kb.py)
_ckb = {}


def kb_job():
    if "j" not in _ckb:
        import crypto_kb
        _ckb["j"] = crypto_kb.CryptoKB(DATA, log=lambda ev, **kw: log(ev, **kw),
                                       alert=lambda text, key=None: alert("crypto_kb", "CRYPTO", text, key=key, mk="CRYPTO"))
    return _ckb["j"]


@app.get("/api/crypto_kb")
def kb_status(_=Depends(auth)):
    return kb_job().status()


@app.get("/api/public/crypto_kb")
def kb_public(_p=Depends(pub_auth)):
    """paper book only - no keys, no account data - so a GitHub job can check it."""
    return kb_job().status()


# 29 Nov 2026: Kalman Breakout Bands on 4-hour bars (BTC buy only, ETH buy and sell), CoinDCX prices (crypto_kb4.py)
_ckb4 = {}


def kb4_job():
    if "j" not in _ckb4:
        import crypto_kb4
        _ckb4["j"] = crypto_kb4.CryptoKB4(DATA, log=lambda ev, **kw: log(ev, **kw),
                                          alert=lambda text, key=None: alert("crypto_kb4", "CRYPTO", text, key=key, mk="CRYPTO"))
    return _ckb4["j"]


@app.get("/api/crypto_kb4")
def kb4_status(_=Depends(auth)):
    return kb4_job().status()


@app.get("/api/public/crypto_kb4")
def kb4_public(_p=Depends(pub_auth)):
    """paper book only - no keys, no account data - so a GitHub job can check it."""
    return kb4_job().status()


# 17 Dec 2026 (Amritpal: "Implement btc eth supertrend live and paper"): Supertrend(10, 4) 4-hour + daily EMA50, BTC / ETH both sides,
# CoinDCX prices (crypto_st4.py); paper always, LIVE per coin through the same switch as the other crypto bots
_cst4 = {}


def st4_job():
    if "j" not in _cst4:
        import crypto_st4
        _cst4["j"] = crypto_st4.CryptoST4(DATA, log=lambda ev, **kw: log(ev, **kw),
                                          alert=lambda text, key=None: alert("crypto_st4", "CRYPTO", text, key=key, mk="CRYPTO"))
    return _cst4["j"]


@app.get("/api/crypto_st4")
def st4_status(_=Depends(auth)):
    return st4_job().status()


@app.get("/api/public/crypto_st4")
def st4_public(_p=Depends(pub_auth)):
    """paper book only - no keys, no account data - so a GitHub job can check it."""
    st = st4_job().status()
    return {k: v for k, v in st.items() if k not in ("live", "lpos", "keys")} | dict(notes=[n for n in st["notes"] if "LIVE" not in n])


# 19 Dec 2026 (Amritpal: "Ok make it live and paper both"): 10/20 EMA cross, daily, buy only, BTC / ETH, CoinDCX prices (crypto_ema.py);
# paper always, LIVE per coin through the same switch as the other crypto bots (claude/ema-10-20-cross-crypto-test.md)
_cema = {}


def ema_job():
    if "j" not in _cema:
        import crypto_ema
        _cema["j"] = crypto_ema.CryptoEMA(DATA, log=lambda ev, **kw: log(ev, **kw),
                                          alert=lambda text, key=None: alert("crypto_ema", "CRYPTO", text, key=key, mk="CRYPTO"))
    return _cema["j"]


@app.get("/api/crypto_ema")
def ema_status(_=Depends(auth)):
    return ema_job().status()


@app.get("/api/public/crypto_ema")
def ema_public(_p=Depends(pub_auth)):
    """paper book only - no keys, no account data - so a GitHub job can check it."""
    st = ema_job().status()
    return {k: v for k, v in st.items() if k not in ("live", "lpos", "keys")} | dict(notes=[n for n in st["notes"] if "LIVE" not in n])


# 5 Dec 2026: ETH 5-minute squeeze breakout + Bollinger walk (crypto_sq.py) - paper books (exit 2% / 6% apart) + LIVE mirror of one book
_csq = {}


def sq_job():
    if "j" not in _csq:
        import crypto_sq
        _csq["j"] = crypto_sq.CryptoSQ(DATA, log=lambda ev, **kw: log(ev, **kw),
                                       alert=lambda text, key=None: alert("crypto_sq", "CRYPTO", text, key=key, mk="CRYPTO"))
    return _csq["j"]


@app.get("/api/crypto_sq")
def sq_status(_=Depends(auth)):
    return sq_job().status()


@app.get("/api/public/crypto_sq")
def sq_public(_p=Depends(pub_auth)):
    """paper books only - no keys, no account data - so a GitHub job can check it."""
    st = sq_job().status()
    return {k: v for k, v in st.items() if k not in ("live", "lpos", "keys")} | dict(notes=[n for n in st["notes"] if "LIVE" not in n])


def _crypto_live_owner(coin):
    """which crypto bot is LIVE on this coin (CoinDCX holds one position per coin, so only one bot may be live per coin)."""
    try:
        if ((ctb_job().st.get("live") or {}).get(coin) or {}).get("on"):
            return "Top Bottom"
    except Exception:  # noqa: BLE001
        pass
    for nm, fn in (("UT Bot", cut_job), ("Kalman Bands", kb_job), ("Kalman 4-hour", kb4_job), ("Supertrend 4-hour", st4_job), ("EMA 10/20 daily", ema_job), ("ETH squeeze", sq_job)):
        try:
            if fn().live_on(coin):
                return nm
        except Exception:  # noqa: BLE001
            pass
    # 19 Dec 2026 (audit): a bot switched OFF that still holds its live CoinDCX position owns the coin until it is flat (two bots on one
    # CoinDCX position: the second's entry added to it and the first's exit closed both)
    try:
        if ctb_job().live_holds(coin):
            return "Top Bottom (switched off, still in a live trade)"
    except Exception:  # noqa: BLE001
        pass
    for nm, fn in (("UT Bot", cut_job), ("Kalman Bands", kb_job), ("Kalman 4-hour", kb4_job), ("Supertrend 4-hour", st4_job), ("EMA 10/20 daily", ema_job), ("ETH squeeze", sq_job)):
        try:
            if fn().live_holds(coin):
                return f"{nm} (switched off, still in a live trade)"
        except Exception:  # noqa: BLE001
            pass
    return None


@app.get("/api/crypto/coindcx")
def coindcx_check(_=Depends(auth)):
    """30 Nov 2026 (Amritpal: "how we will know that coindcx is taking real orders?"): READ-ONLY look at the CoinDCX futures account -
    is the saved key accepted, which positions are open (size, entry, stop) and which bot owns each coin. Places nothing."""
    import crypto_tb
    out = dict(at=datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%d %b %H:%M:%S IST"), keys=False, ok=False,
               positions=[], owners={c: _crypto_live_owner(c) for c in ("BTC", "ETH", "SOL")})
    try:
        d = crypto_tb.DCX(); out["keys"] = d.has_keys()
        if not out["keys"]:
            out["error"] = "no CoinDCX key saved on the server"; return out
        P = d.positions(); out["ok"] = True
        for x in P or []:
            q = float(x.get("active_pos") or 0)
            if q:
                out["positions"].append(dict(pair=x.get("pair"), qty=q, side="LONG" if q > 0 else "SHORT", entry=x.get("avg_price"),
                                             stop=x.get("stop_loss_trigger"), liq=x.get("liquidation_price"), lev=x.get("leverage"),
                                             margin=x.get("locked_margin")))
    except Exception as ex:  # noqa: BLE001
        out["error"] = str(ex)[:200]
    return out


class BotLive(BaseModel):
    bot: str
    coin: str
    live: bool
    inr: int | None = None
    lev: int | None = None
    risk: float | None = None        # 5 Dec 2026: ETH squeeze bot - % of capital risked a trade
    book: str | None = None          # 5 Dec 2026: ETH squeeze bot - which paper book live mirrors ("2%" / "6%")
    books: list[str] | None = None   # 5 Dec 2026: ETH squeeze bot - the ticked books live mirrors together (one combined position)
    password: str = ""
    confirm: str = ""


@app.post("/api/crypto_bot/live")
def crypto_bot_live(body: BotLive, request: Request, _=Depends(auth)):
    """29 Nov 2026: LIVE on CoinDCX for the UT Bot / Kalman Bands books. ON or a bigger size / leverage needs the app password + LIVE;
    OFF is one tap. Refused while another crypto bot is live on the same coin."""
    jobs = {"ut": (cut_job, "UT Bot"), "kb": (kb_job, "Kalman Bands"), "kb4": (kb4_job, "Kalman 4-hour"), "st4": (st4_job, "Supertrend 4-hour"), "ema": (ema_job, "EMA 10/20 daily"),
            "sq": (sq_job, "ETH squeeze")}
    if body.bot not in jobs:
        raise HTTPException(400, "bot ut, kb, kb4, st4, ema or sq")
    coin = body.coin.upper()
    if coin not in ("BTC", "ETH") and not (coin == "SOL" and body.bot == "ema"):     # 19 Dec 2026: SOL live on the EMA 10/20 bot only
        raise HTTPException(400, "coin BTC or ETH (SOL: EMA 10/20 bot only)")
    if body.bot == "sq" and coin != "ETH":
        raise HTTPException(400, "the squeeze bot trades ETH only")
    job, name = jobs[body.bot][0](), jobs[body.bot][1]
    cur = job._lcfg(coin)
    up = (body.live and not cur.get("on")) or (body.inr or 0) > cur.get("inr", 0) or (body.lev or 0) > cur.get("lev", 1) or (body.risk or 0) > cur.get("risk", 0) or bool(set(body.books or []) - set(cur.get("books") or [cur.get("book")]))
    if up:
        ip = request.client.host if request.client else "?"
        n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 900:
            raise HTTPException(429, "too many attempts, wait 15 minutes")
        if body.live and not cur.get("on") and body.confirm.strip().upper() != "LIVE":   # 5 Dec: changing risk while ON needs only the password
            raise HTTPException(400, "type LIVE to confirm")
        if not check_pw(body.password):
            FAILS[ip] = (n + 1, time.time()); raise HTTPException(401, "wrong password")
    if body.live:
        own = _crypto_live_owner(coin)
        if own and own.split(" (")[0] != name:
            raise HTTPException(409, f"{own} is already LIVE on {coin}. CoinDCX holds one position per coin - turn {own} off for {coin} first.")
    try:
        c = job.set_live(coin, body.live, inr=body.inr, lev=body.lev, risk=body.risk, book=body.book, books=body.books) if body.bot == "sq" else \
            job.set_live(coin, body.live, inr=body.inr, lev=body.lev)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    log("crypto_bot_live", bot=body.bot, coin=coin, on=body.live, inr=c.get("inr"), lev=c.get("lev"))
    try:                                                    # 5 Dec 2026: Go live (Auto) turns back on the crypto bots you left live
        ac = auto_cfg(); cs = [tuple(x) for x in (ac.get("crypto_set") if "crypto_set" in ac else _crypto_set_now())]
        cs = [x for x in cs if x != (body.bot, coin)] + ([(body.bot, coin)] if body.live else [])
        ac["crypto_set"] = cs; _auto_save(ac)
    except Exception:  # noqa: BLE001
        pass
    return dict(ok=True, cfg=c)


# ------------------------------------------------------------------ 4 Dec 2026: every bot's trades + their charts (Auto › Bot trades)
_BT = {}


def _tok_of(exch, tsym):
    """token of a futures / options contract from Angel's scrip master (None when it has expired out of the master)."""
    if not tsym:
        return None
    try:
        for x in broker._master():
            if x.get("exch_seg") == exch and x.get("symbol") == tsym:
                return str(x.get("token"))
    except Exception:  # noqa: BLE001
        pass
    return None


_SC = {}          # symbol -> (day fetched, daily candles)


def _sys_trades(J):
    """10 Dec 2026 (Amritpal: "closing basis chart of my holdings negating manual buys and sells"): the stock trades the app's systems
    made - open and closed - leaving out My picks, adopted holdings (bought by hand, later handed to a system) and still-waiting GTTs."""
    out = []
    keep = lambda e: e.get("system") and e.get("system") != "My pick" and e.get("kind") not in ("MY_GTT", "ADOPT")  # noqa: E731
    for sym, e in J.items():
        if sym.startswith("_") or not isinstance(e, dict) or not keep(e) or (e.get("state") or "open") in ("pending", "cancelled"):
            continue
        if e.get("entry") and e.get("qty"):
            out.append(dict(sym=sym, sys=e["system"], d0=str(e.get("filled") or e.get("since"))[:10], entry=float(e["entry"]), qty=int(e["qty"]), d1=None, exit=None))
    for k, e in (J.get("_done") or {}).items():
        if not isinstance(e, dict) or not keep(e) or e.get("state") == "cancelled" or not e.get("exit") or not e.get("entry") or not e.get("qty"):
            continue
        out.append(dict(sym=k.split(":")[0], sys=e["system"], d0=str(e.get("filled") or e.get("since"))[:10], entry=float(e["entry"]), qty=int(e["qty"]),
                        d1=str(e.get("ended"))[:10], exit=float(e["exit"])))
    return out


def sys_curve(J=None, candles=None):
    """daily-close P&L of the system trades only: open trades marked at each day's close, closed trades at their exit price from the
    exit day on. -> dict(days=[{d, pnl, inv, n}], trades=[...], missing=[symbols without candles])."""
    T = _sys_trades(J if J is not None else journal())
    if not T:
        return dict(days=[], trades=[], missing=[])
    d0 = min(t["d0"] for t in T); today = ist_now().date().isoformat(); C, missing = {}, []
    for sym in sorted({t["sym"] for t in T}):
        try:
            if candles is not None:
                rows = candles(sym)
            else:
                rows = _daily(sym, min(800, max(30, (ist_now().date() - date.fromisoformat(d0)).days + 10)))
            C[sym] = {r[0]: float(r[4]) for r in rows}
        except Exception:  # noqa: BLE001
            missing.append(sym)
    dates = sorted({d for c in C.values() for d in c if d >= d0})
    last = {}; out = []
    for d in dates:
        pnl = inv = 0.0; n = 0
        for t in T:
            if t["d0"] > d:
                continue
            if t["d1"] and t["d1"] <= d:
                pnl += (t["exit"] - t["entry"]) * t["qty"]; continue
            c = C.get(t["sym"], {}).get(d)
            if c is not None:
                last[t["sym"]] = c
            px = last.get(t["sym"], t["entry"])
            pnl += (px - t["entry"]) * t["qty"]; inv += t["entry"] * t["qty"]; n += 1
        out.append(dict(d=d, pnl=round(pnl), inv=round(inv), n=n))
    for t in T:
        px = t["exit"] if t["exit"] is not None else last.get(t["sym"])
        t["pnl"] = round((px - t["entry"]) * t["qty"]) if px is not None else None
    return dict(days=out, trades=sorted(T, key=lambda t: t["d0"]), missing=missing)


@app.get("/api/portfolio/system_curve")
def portfolio_system_curve(_=Depends(auth)):
    return sys_curve()


@app.get("/api/auto/trades")
def auto_trades(days: int = 30, _=Depends(auth)):
    """read-only: open and recent trades of every bot, with the stop / target / exit each one used and where its chart comes from."""
    import bot_trades as BT
    out = []; errs = []
    def add(name, fn):
        try:
            out.extend(fn())
        except Exception as ex:  # noqa: BLE001
            errs.append(f"{name}: {str(ex)[:80]}")
    add("stocks", lambda: BT.stocks(journal(), auto_syms=_auto_logged()))
    add("option trader", lambda: BT.opt_trader(otr_job().st, otr_job().hp, days))
    for nm in STRD_NAMES:
        add(f"straddle {nm}", lambda nm=nm: BT.straddle(strd_job(nm), strd_job(nm).hp, nm))
    add("turtle", lambda: BT.turtle(tmcx_job().st, _tok_of))
    for inst in TB_DIRS:
        add(f"top bottom {inst}", lambda inst=inst: BT.top_bottom(inst, TB_NAME.get(inst, inst), _tbdir(inst), _tok_of))
    import crypto_tb as _ct
    pair = lambda c: _ct.PAIRS.get(c)  # noqa: E731
    add("crypto kb", lambda: BT.crypto_book("Kalman daily", kb_job().st, "1D", pair, "kalman"))
    add("crypto kb4", lambda: BT.crypto_book("Kalman 4-hour", kb4_job().st, "240", pair, lambda c: "kalman_trend" if c == "BTC" else "kalman"))
    add("crypto ut", lambda: BT.crypto_book("UT Bot 4-hour", cut_job().st, "240", pair, "ut"))
    add("crypto st4", lambda: BT.crypto_book("Supertrend 4-hour", st4_job().st, "240", pair, None))
    add("crypto ema", lambda: BT.crypto_book("EMA 10/20 daily", ema_job().st, "1D", pair, None))
    add("crypto tb", lambda: BT.crypto_tb(ctb_job().st, pair))
    add("eth squeeze", lambda: BT.crypto_sq(sq_job().st))
    add("condors", lambda: BT.condor(condor_job()))
    add("moomoo", lambda: BT.moomoo(mmtb_job().st))
    cut = time.time() - days * 86400
    out = [t for t in out if t.get("state") != "pending" and (t.get("state") == "open" or (t.get("exit_t") or t.get("entry_t") or 0) >= cut)]
    out.sort(key=lambda t: (t.get("state") != "open", -(t.get("exit_t") or t.get("entry_t") or 0)))
    # 4 Dec 2026 (Amritpal: "show bot trades overall and strategy wise returns"): closed trades per strategy - count, won, Rs P&L
    # (India: real fills for live trades where the bot records them, else the bot's own price; before charges) and the average % a trade
    def ret(t):
        if t.get("pnl_pct") is not None:
            return float(t["pnl_pct"])
        if t.get("entry") and t.get("exit") is not None:
            e, x = (t.get("live_entry") or t["entry"]), (t.get("live_exit") if t.get("live_exit") is not None else t["exit"])
            return ((e - x) if t.get("side") == "SELL" else (x - e)) / e * 100
        return None
    S = {}
    for t in out:
        k = t["bot"]; g = S.setdefault(k, dict(bot=k, n=0, won=0, pnl=0.0, has_rs=False, pcts=[], open=0, live=0, paper=0, mk=t.get("mk")))
        if t["state"] == "open":
            g["open"] += 1; continue
        r = ret(t); g["n"] += 1; g["live" if t.get("live") else "paper"] += 1
        if r is None and t.get("pnl") is not None:                 # condors: no price % - win / loss from the Rs P&L
            g["won"] += t["pnl"] > 0; g.setdefault("seq", []).append((t.get("exit_t") or 0, 1 if t["pnl"] > 0 else -1))
        if r is not None:
            g["pcts"].append(r); g["won"] += r > 0; g.setdefault("seq", []).append((t.get("exit_t") or 0, r))
        rs = t.get("pnl")
        if t.get("live_entry") is not None and t.get("live_exit") is not None and t.get("qty"):
            rs = (t["live_exit"] - t["live_entry"]) * t["qty"]
        if rs is not None:
            g["pnl"] += float(rs); g["has_rs"] = True
    summ = []
    for g in S.values():
        P = g.pop("pcts"); g["avg_pct"] = round(sum(P) / len(P), 2) if P else None; g["sum_pct"] = round(sum(P), 2) if P else None
        g["best_pct"] = round(max(P), 2) if P else None; g["worst_pct"] = round(min(P), 2) if P else None
        run = worst = 0                                             # 5 Dec 2026: longest run of losing trades, in time order
        for _, x in sorted(g.pop("seq", [])):
            run = run + 1 if x <= 0 else 0; worst = max(worst, run)
        g["loss_run"] = worst
        g["pnl"] = round(g["pnl"]) if g.pop("has_rs") else None; summ.append(g)
    summ.sort(key=lambda g: -(g["n"] + g["open"]))
    tot = dict(n=sum(g["n"] for g in summ), won=sum(g["won"] for g in summ), open=sum(g["open"] for g in summ),
               pnl=round(sum(g["pnl"] or 0 for g in summ if g.get("mk") != "CRYPTO")),      # India bots only (the ETH squeeze books add paper Rs)
               live_pnl=round(sum((t.get("pnl") or 0) for t in out if t["state"] == "closed" and t.get("live") and t.get("mk") != "CRYPTO")))
    return dict(trades=out, summary=summ, total=tot, days=days, errors=errs, at=ist_now().isoformat(timespec="minutes"))


def _order_log():
    """symbol -> [{order_id, side, qty, date}] of every real order the server sent (orders.jsonl 'order' lines), oldest first."""
    out = {}
    try:
        for line in open(os.path.join(DATA, "orders.jsonl")):
            if '"order"' not in line:
                continue
            try:
                x = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if x.get("kind") != "order" or not x.get("symbol"):
                continue
            out.setdefault(str(x["symbol"]), []).append(dict(order_id=x.get("order_id"), side=x.get("side"), qty=x.get("qty"),
                                                             date=x.get("ist_date") or str(x.get("t", ""))[:10]))
    except Exception:  # noqa: BLE001
        pass
    return out


# 14 Dec 2026 (Amritpal: "Are all live system working or there is limitation of margin. Each day I need to know how many system
# working normally or how many not"): one health reading per system from the server's own event log (orders.jsonl: every order,
# rejection, bot note, alert) over the last 24 hours. A system is
#   problem  any error / rejection / refusal (not margin)            -> red
#   margin   anything blocked or cut by margin / cash / wallet room   -> amber
#   ok       ran with no trouble (orders sent, or nothing to do)      -> green
# Safety skips (thin book, wide spread, stale plan) are counted but are normal. Pushed once a day after the India close.
HEALTH_CATS = [  # (key, label, kind prefixes, alert kinds)
    ("stocks_in", "India stocks (buys, sells, stops)", ("order", "dry", "gtt_", "auto_", "filled", "topup", "in_fill", "journal_fix", "sync_error"),
     ("auto", "exit", "stop", "nostop", "filled", "raised", "sold", "stop_missing", "margin", "morning", "guard")),
    ("basket", "Baskets", ("basket", "terminal_baskets"), ("basket",)),
    ("tb", "Top Bottom (India / MCX)", ("tb_", "tbmin", "tbmcx"), ("tb",)),
    ("turtle", "Turtle", ("turtle",), ("turtle_mcx",)),
    ("opt_trader", "Option trader", ("opt_trader",), ("opt_trader",)),
    ("straddle", "Expiry straddles", ("straddle",), ("straddle",)),
    ("condor", "Condors", ("condor",), ("condor",)),
    ("putmom", "Put momentum", ("putmom",), ("putmom",)),
    ("mm_us", "moomoo US", ("us_", "mm_tb", "mm_plan", "mm_tidy", "world_"), ("mm_tb", "mm_plan")),
    ("mm_au", "moomoo ASX", (), ()),
    ("crypto_tb", "Crypto Top Bottom", ("crypto_tb", "crypto_live"), ("crypto_tb",)),
    ("crypto_ut", "Crypto UT bot", ("crypto_ut",), ("crypto_ut",)),
    ("crypto_kb", "Crypto Kalman", ("crypto_kb",), ("crypto_kb",)),
    ("crypto_st4", "Crypto Supertrend", ("crypto_st4",), ("crypto_st4",)),
    ("crypto_ema", "Crypto EMA 10/20", ("crypto_ema",), ("crypto_ema",)),
    ("crypto_sq", "ETH squeeze", ("crypto_sq",), ("crypto_sq",)),
]
_H_MARGIN = re.compile(r"margin|insufficient|fund|shortfall|short of|cash short|waiting for cash|wait for cash|no wallet room|wallet room|"
                       r"not enough (cash|money|balance)|balance", re.I)
_H_BAD = re.compile(r"reject|refused|refuse|fail|does not support|not support|error|exception|denied|invalid|CANCEL FAILED|not placed|"
                    r"could not|couldn't|unable", re.I)
_H_SKIP = re.compile(r"skipped|thin book|spread|stale|paper record only|held back|order not found|AB9028|\(remembered\)|watches [0-9.]+ itself", re.I)


def _h_cat(r):
    k = str(r.get("kind") or ""); ak = str(r.get("akind") or "")
    txt = " ".join(str(r.get(f) or "") for f in ("note", "text", "msg", "error", "err", "why", "reason", "detail", "status", "done"))
    mk = str(r.get("mk") or r.get("market") or "").upper()
    if k in ("alert",):
        for key, _l, _p, aks in HEALTH_CATS:
            if ak in aks:
                if key == "mm_us" and (mk in ("ASX", "AU") or "ASX" in txt or "AU." in txt):
                    return "mm_au", txt
                return key, txt
        return None, txt
    if k.endswith(("research_error", "optbt_error", "push_error", "warm_error", "nse_industry_error", "arb_bt_error", "tl_scan_error",
                   "tl_error", "loop_error")) or k.startswith(("optbt", "research", "nse_industry", "arb_", "tl_", "us_snap", "perf")):
        return None, txt
    for key, _l, pre, _a in HEALTH_CATS:
        if pre and k.startswith(pre):
            if key == "mm_us" and (mk in ("ASX", "AU") or " AU." in f" {txt}" or "ASX" in txt):   # world_tidy lines carry "ASX:SYM"
                return "mm_au", txt
            return key, txt
    return None, txt


def live_health(hours=24):
    cut = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
    H = {k: dict(key=k, label=l, events=0, orders=0, skips=0, margin=[], problems=[], last=None) for k, l, _p, _a in HEALTH_CATS}
    p = os.path.join(DATA, "orders.jsonl")
    if os.path.exists(p):
        try:
            sz = os.path.getsize(p)
            with open(p, "rb") as f:
                f.seek(max(0, sz - 6_000_000)); raw = f.read().decode("utf-8", "ignore").splitlines()
        except Exception:  # noqa: BLE001
            raw = []
        for ln in raw:
            try:
                r = json.loads(ln)
            except Exception:  # noqa: BLE001
                continue
            if str(r.get("t") or "") < cut:
                continue
            key, txt = _h_cat(r)
            if not key:
                continue
            h = H[key]; k = str(r.get("kind") or ""); h["events"] += 1; h["last"] = r.get("t")
            line = (txt.strip() or k)[:180]
            when = str(r.get("t") or "")
            if k in ("order", "us_order", "mm_plan_order", "gtt_buy") or "order sent" in txt or "LIVE order" in txt:
                h["orders"] += 1
            if _H_MARGIN.search(txt) and (k.endswith("error") or _H_BAD.search(txt) or re.search(r"wait|short|cut|no wallet", txt, re.I)):
                h["margin"].append(dict(t=when, text=line))
            elif _H_SKIP.search(txt):                     # safety skips and harmless broker answers (an order already gone, a remembered fallback)
                h["skips"] += 1
            elif k.endswith("_error") or k in ("order_error", "gtt_error", "mm_plan_rejected", "gtt_cancel_error") or _H_BAD.search(txt):
                h["problems"].append(dict(t=when, text=line))
    out = []
    for h in H.values():
        h["status"] = "problem" if h["problems"] else "margin" if h["margin"] else "ok"
        h["problems"] = h["problems"][-5:]; h["margin"] = h["margin"][-5:]
        out.append(h)
    n = {s: sum(1 for h in out if h["status"] == s) for s in ("ok", "margin", "problem")}
    return dict(at=ist_now().isoformat(timespec="minutes"), hours=hours, counts=n, systems=out)


@app.get("/api/live/health")
def live_health_api(hours: int = 24, _=Depends(auth)):
    return live_health(max(1, min(hours, 168)))


def health_push(intraday=False):
    """once a day after the India close: how many systems ran normally, which were limited by margin, which had problems, and each
    system's P&L today. 16 Dec 2026: also at 10:30 and 13:30 IST - the last 2 hours, sent only when a system had a problem."""
    try:
        H = live_health(2 if intraday else 24)
    except Exception as ex:  # noqa: BLE001
        log("health_error", error=str(ex)[:160]); return
    act = [h for h in H["systems"] if h["events"]]
    bad = [h for h in act if h["status"] == "problem"]; mg = [h for h in act if h["status"] == "margin"]
    if intraday:
        if bad:
            t_ = ist_now()
            alert("info", "", f"Check {t_:%H:%M}: {len(bad)} system{'s' if len(bad) != 1 else ''} with problems in the last 2 hours: "
                  + "; ".join(f"{h['label']} ({h['problems'][-1]['text'][:80]})" for h in bad) + ". Details: Auto › Today's check.",
                  key=f"health:{t_.date()}:{t_.hour}")
        return
    ok = len(act) - len(bad) - len(mg)
    txt = f"Daily check: {ok} system{'s' if ok != 1 else ''} ran normally"
    if mg:
        txt += f" · {len(mg)} limited by margin: " + "; ".join(f"{h['label']} ({h['margin'][-1]['text'][:70]})" for h in mg)
    if bad:
        txt += f" · {len(bad)} with problems: " + "; ".join(f"{h['label']} ({h['problems'][-1]['text'][:70]})" for h in bad)
    if not mg and not bad:
        txt += " · nothing blocked"
    try:                                                   # 16 Dec 2026: + today's P&L per system (India ₹)
        P = _live_pnl(); tt = (P.get("total") or {}).get("today")
        per = [f"{g['bot']} {'+' if g['today'] >= 0 else '−'}₹{abs(g['today']):,.0f}" for g in P.get("summary") or [] if g.get("today") and g.get("ccy") == "₹"]
        if tt is not None:
            txt += f" · Today {'+' if tt >= 0 else '−'}₹{abs(tt):,.0f}" + (f" ({', '.join(per[:8])})" if per else "")
    except Exception as ex:  # noqa: BLE001
        log("health_pnl_error", error=str(ex)[:160])
    alert("info", "", txt + ". Details: Journal › Live results.", key="health:" + ist_now().date().isoformat())


@app.get("/api/live/pnl")
def live_pnl(fresh: int = 0, _=Depends(auth)):
    _HB["plan_seen"] = time.time()
    return _live_pnl() if fresh else swr("live_pnl", _live_pnl, 15, 120)


def _live_pnl():
    """13 Dec 2026 (Amritpal: "All this should be at one place, in fact should display in app, by matching with respective orders placed
    in each broker"): every LIVE trade since each bot started, per system - realised P&L (the broker fills the bot recorded), open
    positions marked to the broker's price, the order / fill evidence for each, and the holdings no system owns. Read-only.
    Match levels: 'broker' = the broker shows it now (Angel holding qty, CoinDCX position, moomoo deal) or the bot stored the broker's
    fill price; 'order' = an order id is in the server's order log; 'bot' = only the bot's own record (check it in the broker app)."""
    A = auto_trades(days=36500)
    T = [t for t in A.get("trades") or [] if t.get("live")]
    OL = _order_log(); errs = list(A.get("errors") or [])
    try:
        acc = account_cached(30); H = {h["symbol"]: h for h in acc.get("holdings") or [] if (h.get("qty") or 0) > 0}
    except Exception as ex:  # noqa: BLE001
        acc, H = None, {}; errs.append(f"Angel holdings: {str(ex)[:80]}")
    J = journal(); used = set()
    FO = {}
    try:
        FO = {p["tsym"]: p for p in broker.fo_positions() or [] if p.get("tsym")}
    except Exception as ex:  # noqa: BLE001
        errs.append(f"Angel F&O positions: {str(ex)[:80]}")
    def _tsym(t):
        n = str(t.get("tsym") or t.get("name") or "")
        return t.get("tsym") or (n.split("· ")[-1].replace(" (sold)", "").strip())
    deals = {}
    try:
        if getattr(moomoo, "enabled", False):
            for d in moomoo.us_deals(40) or []:
                deals.setdefault(str(d.get("sym") or d.get("code") or "").split(".")[-1], []).append(d)
    except Exception:  # noqa: BLE001
        pass
    rows = []
    for t in T:
        sym = t.get("name"); mk = t.get("mk"); r = dict(t); r.pop("chart", None)
        # 16 Dec 2026: the Top Bottom cash bots (BEL / L&T / BANKBEES) record their share as "BEL-EQ" on NFO - it is an Angel holding
        if str(sym or "").endswith("-EQ"):
            sym = sym[:-3]; mk = "NSE"; r.update(name=sym, mk="NSE")
        ev = []; lvl = "bot"
        if mk == "NSE":
            orders = OL.get(sym) or []
            if orders:
                lvl = "order"; ev.append("order id " + ", ".join(str(o["order_id"]) for o in orders[-3:] if o.get("order_id")))
            if t["state"] == "open":
                h = H.get(sym); used.add(sym)
                if h:
                    lvl = "broker"; ev.append(f"Angel holds {h['qty']}")
                    ltp = h.get("ltp") or h.get("close")
                    if ltp and t.get("entry") and t.get("qty"):
                        r["ltp"] = ltp; r["unreal"] = round((float(ltp) - float(t["entry"])) * float(t["qty"]))
                else:
                    ev.append("not in your Angel holdings now")
        elif mk in ("NFO", "BFO", "MCX") and t["state"] == "open" and FO.get(_tsym(t)):
            p_ = FO[_tsym(t)]; lvl = "broker"
            ev.append(f"Angel position {p_['netqty']:+d} at avg {p_.get('avg') or 0:,.2f}")
            r.update(ltp=p_.get("ltp"), unreal=round(p_.get("pnl") or 0), qty_broker=p_["netqty"],
                     ppt=abs((p_.get("pnl") or 0) / ((p_["ltp"] - p_["avg"]) or 1)) if p_.get("avg") and p_.get("ltp") and abs(p_["ltp"] - p_["avg"]) > 1e-9 else None)
        elif mk in ("NFO", "BFO", "MCX"):
            if t.get("live_entry") is not None or t.get("entry") is not None:
                lvl = "broker" if t.get("live_entry") is not None or str(t.get("bot", "")).startswith("Top Bottom") else lvl
                ev.append("fill recorded by the bot")
        elif mk in ("US", "ASX"):
            if deals.get(sym):
                lvl = "broker"; ev.append(f"{len(deals[sym])} moomoo deal(s) in the last 40 days")
            else:
                ev.append("moomoo deal older than 40 days or not found")
        elif mk == "CRYPTO":
            lvl = "order"; ev.append("CoinDCX order sent by the bot (leg recorded)")
        r["match"] = lvl; r["evidence"] = " · ".join(ev)
        if t["state"] == "closed":
            if t.get("live_entry") is not None and t.get("live_exit") is not None and t.get("qty"):
                sg = -1 if t.get("side") == "SELL" else 1
                r["real"] = round((float(t["live_exit"]) - float(t["live_entry"])) * float(t["qty"]) * sg)
            elif t.get("pnl") is not None:
                r["real"] = round(float(t["pnl"]))
        rows.append(r)
    # 13 Dec 2026 (Amritpal: "If angel holdings are within system then they should show as bot system"): an Angel holding the journal
    # puts under a system (bought by you from a signal, or adopted) counts as an open position of that system, at Angel's price
    import bot_trades as _BTm
    used |= {r.get("name") for r in rows if r["state"] == "open"}
    for sym, h in H.items():
        sysn = (J.get(sym) or {}).get("system")
        if sym in used or not sysn:
            continue
        ltp = h.get("ltp") or h.get("close"); avg = h.get("avg"); e = J.get(sym) or {}
        rows.append(dict(id=f"hold:{sym}", bot=sysn, name=sym, mk="NSE", side="BUY", state="open", live=True, entry=avg, qty=h["qty"],
                         entry_t=_BTm.ts_of(e.get("filled") or e.get("since")), ltp=ltp, stop=e.get("stop"),
                         unreal=round((float(ltp) - float(avg)) * float(h["qty"])) if ltp and avg else None, match="broker",
                         evidence=f"Angel holds {h['qty']} at avg {float(avg or 0):,.2f} · {'adopted' if e.get('kind') == 'ADOPT' else 'bought by you'} under {sysn}"))
        used.add(sym)
    # 13 Dec 2026 (Amritpal: "Show open risk after moving stop losses as on today"): for each open position with a stop -
    # risk_now = what it gives back from today's price to its current stop; at_stop = its P&L if that stop fills (+ = profit locked)
    for r in rows:
        if r["state"] != "open":
            continue
        stp = r.get("stop_now") if r.get("stop_now") is not None else r.get("stop")
        px = r.get("ltp"); e = r.get("entry"); sg = -1 if r.get("side") == "SELL" else 1
        if r.get("mk") == "NSE" and px is None and r.get("name") in H:
            px = H[r["name"]].get("ltp") or H[r["name"]].get("close")
        ppt = r.get("ppt")                                   # Rs per 1 point of price (F&O / MCX, from Angel's own P&L)
        if ppt is None and r.get("mult") and r.get("lots"):
            ppt = float(r["mult"]) * float(r["lots"])
        if ppt is None and r.get("mk") == "NSE":
            ppt = float(r.get("qty") or 0) or None
        if stp is None or px is None or not ppt:
            r["risk_now"] = None; continue
        r["stop_used"] = stp
        r["risk_now"] = round(max(0.0, (float(px) - float(stp)) * sg) * ppt)
        if e is not None:
            r["at_stop"] = round((float(stp) - float(e)) * sg * ppt)
    # 16 Dec 2026 (Amritpal: "with live prices gain loss today and overall gain loss till now each system"): today's P&L per position -
    # open India stocks: price now vs yesterday's close (vs the fill if bought today); F&O / MCX bought today: Angel's P&L; trades closed
    # today: their realised P&L; US: moomoo price now vs its previous close. Others (crypto, older F&O) are left out of "today".
    tday = ist_now().date(); us_open = [r for r in rows if r["state"] == "open" and r.get("mk") == "US"]
    snapU = {}
    if us_open and getattr(moomoo, "enabled", False):
        try:
            snapU = moomoo.snapshot(sorted({r["name"] for r in us_open}))
        except Exception:  # noqa: BLE001
            snapU = {}
    def _d(t_):
        try:
            return datetime.fromtimestamp(float(t_), ist_now().tzinfo).date() if t_ else None
        except Exception:  # noqa: BLE001
            return None
    for r in rows:
        td = None
        if r["state"] == "closed":
            if _d(r.get("exit_t")) == tday:
                td = r.get("real") if r.get("real") is not None else r.get("pnl_ccy")
        elif r.get("mk") == "NSE":
            h = H.get(r.get("name")) or {}; px = r.get("ltp") or h.get("ltp"); q = float(r.get("qty") or h.get("qty") or 0)
            base = float(r.get("entry") or 0) if _d(r.get("entry_t")) == tday else (h.get("close") or None)
            if px and base and q:
                td = (float(px) - float(base)) * q * (-1 if r.get("side") == "SELL" else 1)
        elif r.get("mk") in ("NFO", "BFO", "MCX"):
            if _d(r.get("entry_t")) == tday and r.get("unreal") is not None:
                td = r["unreal"]
        elif r.get("mk") == "US":
            s_ = snapU.get(r.get("name")) or {}; q = float(r.get("qty") or 0)
            base = float(r.get("entry") or 0) if _d(r.get("entry_t")) == tday else s_.get("prev")
            if s_.get("last") and base and q:
                td = (s_["last"] - float(base)) * q
        r["today"] = round(td) if td is not None else None
    S = {}
    for r in rows:
        g = S.setdefault(r["bot"], dict(bot=r["bot"], mk=r.get("mk"), closed=0, won=0, open=0, real=0.0, unreal=0.0, has_real=False, has_unreal=False,
                                        risk=0.0, at_stop=0.0, no_stop=0, today=0.0, has_today=False,
                                        ccy="US$" if r.get("mk") == "US" else "A$" if r.get("mk") == "ASX" else "₹", unmatched=0, first=None))
        if r.get("today") is not None:
            g["today"] += r["today"]; g["has_today"] = True
        g["first"] = min(x for x in (g["first"], r.get("entry_t")) if x) if (g["first"] or r.get("entry_t")) else None
        if r["state"] == "open":
            g["open"] += 1
            if r.get("risk_now") is not None:
                g["risk"] += r["risk_now"]; g["at_stop"] += r.get("at_stop") or 0
            else:
                g["no_stop"] += 1
            if r.get("unreal") is not None:
                g["unreal"] += r["unreal"]; g["has_unreal"] = True
        else:
            g["closed"] += 1
            v = r.get("real")
            if v is None and r.get("pnl_ccy") is not None:
                v = r["pnl_ccy"]
            if v is not None:
                g["real"] += float(v); g["has_real"] = True; g["won"] += v > 0
            elif r.get("pnl_pct") is not None:
                g["won"] += float(r["pnl_pct"]) > 0
        g["unmatched"] += r["match"] == "bot"
    summ = []
    for g in S.values():
        g["real"] = round(g["real"]) if g.pop("has_real") else None; g["unreal"] = round(g["unreal"]) if g.pop("has_unreal") else None
        g["risk"] = round(g["risk"]); g["at_stop"] = round(g["at_stop"]); g["today"] = round(g["today"]) if g.pop("has_today") else None
        summ.append(g)
    summ.sort(key=lambda g: (g["ccy"] != "₹", -((g["real"] or 0) + (g["unreal"] or 0))))
    # 13 Dec 2026 (Amritpal: "It's not showing portfolio of angel unrealized gain"): every Angel holding, at Angel's own average and
    # price (what the Angel app shows), whether a bot bought it, you bought it under a system, or no system holds it
    other = []; hold = []
    botsym = {r.get("name"): r.get("bot") for r in rows if r["state"] == "open" and r.get("mk") == "NSE" and r.get("bot")}
    for sym, h in H.items():
        ltp = h.get("ltp") or h.get("close"); avg = h.get("avg")
        u = round((float(ltp) - float(avg)) * float(h["qty"])) if ltp and avg else None
        e_ = J.get(sym) or {}; cl_ = h.get("close")
        x = dict(symbol=sym, qty=h["qty"], avg=avg, ltp=ltp, unreal=u, value=round(float(ltp) * float(h["qty"])) if ltp else None,
                 system=e_.get("system") or botsym.get(sym), bot=sym in used, basket=e_.get("basket_name"),
                 stop=e_.get("gtt_trigger") or e_.get("stop"), since=str(e_.get("filled") or e_.get("since") or "")[:10] or None,
                 # 16 Dec 2026 (Portfolio = the one P&L screen): today's change, as broker apps show it
                 today=round((float(ltp) - float(cl_)) * float(h["qty"])) if ltp and cl_ else None,
                 chg=round((float(ltp) / float(cl_) - 1) * 100, 2) if ltp and cl_ else None)
        hold.append(x)
        if sym not in used:
            other.append(x)
    other.sort(key=lambda o: -(o["unreal"] or 0)); hold.sort(key=lambda o: -(o["value"] or 0))
    inr = [g for g in summ if g["ccy"] == "₹"]
    tot = dict(real=round(sum(g["real"] or 0 for g in inr)), unreal=round(sum(g["unreal"] or 0 for g in inr)),
               other_unreal=round(sum(o["unreal"] or 0 for o in other)), trades=sum(g["closed"] for g in summ), open=sum(g["open"] for g in summ),
               angel_unreal=round(sum(o["unreal"] or 0 for o in hold)), angel_value=round(sum(o["value"] or 0 for o in hold)), angel_n=len(hold),
               angel_cost=round(sum(float(o["avg"] or 0) * float(o["qty"]) for o in hold)),
               risk=round(sum(g["risk"] for g in inr)), at_stop=round(sum(g["at_stop"] for g in inr)), no_stop=sum(g["no_stop"] for g in inr),
               unmatched=sum(g["unmatched"] for g in summ), today=round(sum(g["today"] or 0 for g in inr)),
               angel_today=round(sum((float(h.get("ltp") or 0) - float(h.get("close") or h.get("ltp") or 0)) * float(h["qty"]) for h in H.values() if h.get("ltp"))))
    fo = [dict(tsym=k, exchange=p.get("exchange"), qty=p.get("netqty"), avg=p.get("avg"), ltp=p.get("ltp"), pnl=round(p.get("pnl") or 0),
               bot=next((r["bot"] for r in rows if r["state"] == "open" and _tsym(r) == k), None)) for k, p in FO.items() if p.get("netqty")]
    return dict(at=ist_now().isoformat(timespec="minutes"), summary=summ, trades=sorted(rows, key=lambda r: -(r.get("exit_t") or r.get("entry_t") or 0)),
                other=other, holdings=hold, total=tot, errors=errs, fo=fo)


class BTChart(BaseModel):
    src: str
    exch: str = ""
    token: str = ""
    iv: str = "FIVE_MINUTE"
    pair: str = ""
    res: str = "60"
    t0: int = 0
    t1: int = 0
    ind: str = ""
    und: str = ""          # 5 Dec 2026: the option's underlying (option trader) - shown when Angel has no candles for the option itself


_CHD = []         # 5 Dec 2026 ("Still no chart"): the last 30 trade-chart requests - counts only, no prices - for /api/public/chart_diag


@app.get("/api/public/chart_diag")
def chart_diag(_p=Depends(pub_auth)):
    """what the trade charts got back (contract ids, candle counts, time range, notes) - no prices, no account data, no Angel calls."""
    return dict(at=ist_now().isoformat(timespec="seconds"), rows=list(reversed(_CHD)))


@app.post("/api/auto/chart")
def auto_chart(body: BTChart, _=Depends(auth)):
    """candles around a bot trade: Angel (NFO / BFO / MCX / NSE token, 5-minute or daily) or CoinDCX futures (crypto). -> bars [[epoch, o, h, l, c]]."""
    import bot_trades as BT
    now = int(time.time()); t0 = body.t0 or now - 5 * 86400; t1 = min(body.t1 or now, now)
    warm = {"ONE_DAY": 160 * 86400}.get(body.iv, 0) if body.src == "angel" else {"1D": 260 * 86400, "240": 45 * 86400, "60": 12 * 86400, "5": 86400}.get(body.res, 0)
    if body.src == "angel" and body.iv != "ONE_DAY":
        warm = 2 * 86400                                       # RSI / BB warm-up from the previous session
    t0 -= warm
    key = (body.src, body.exch, body.token, body.iv, body.pair, body.res, t0 // 300, t1 // 300, body.ind, body.und)
    hit = _BT.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    bars = []
    if body.src == "angel":
        if body.exch not in ("NFO", "BFO", "MCX", "NSE", "BSE") or not (body.token.isdigit() or (not body.token and body.und)):
            raise HTTPException(400, "bad contract")
        if not body.token:                                                  # 5 Dec 2026: expired contract -> its underlying straight away
            tk = None
            try:                                   # 6 Dec 2026: NSE stocks from the broker's equity token list (the master is trimmed to F&O)
                if not getattr(broker, "tokens", None) and hasattr(broker, "_session"):
                    broker._session()                  # loads the equity token list
                tk = (getattr(broker, "tokens", None) or {}).get(f"{body.und.upper()}-EQ", {}).get("token")
            except Exception:  # noqa: BLE001
                tk = None
            body.exch, body.token = "NSE", str(tk or _tok_of("NSE", f"{body.und.upper()}-EQ") or "")
            if not body.token.isdigit():
                raise HTTPException(404, f"no chart for {body.und}")
        try:
            if body.iv == "ONE_DAY":
                days = max(30, min(400, (now - t0) // 86400 + 40))
                for x in broker.candles_ex(body.exch, body.token, days):
                    bars.append([BT.ts_of(x[0]), x[1], x[2], x[3], x[4]])
            else:
                iv = body.iv if body.iv in ("ONE_MINUTE", "FIVE_MINUTE", "FIFTEEN_MINUTE", "ONE_HOUR") else "FIVE_MINUTE"
                days = max(1, min(30, (now - t0) // 86400 + 1))
                for x in broker.candles_int(body.exch, body.token, iv, days):
                    bars.append([BT.ts_of(x[0]), x[1], x[2], x[3], x[4], x[5] if len(x) > 5 else 0])
        except Exception as ex:  # noqa: BLE001
            _CHD.append(dict(at=ist_now().strftime("%d %b %H:%M:%S"), src="angel", exch=body.exch, token=body.token, iv=body.iv, err=angel_msg(ex)[:160])); del _CHD[:-30]
            raise HTTPException(502, f"Angel candles: {angel_msg(ex)[:120]}")
    elif body.src == "dcx":
        import crypto_tb as _ct
        if body.pair not in _ct.PAIRS.values() or body.res not in ("1", "5", "15", "60", "240", "1D"):
            raise HTTPException(400, "bad pair")
        step = {"1D": 86400, "240": 14400, "60": 3600}.get(body.res, 300)
        a = max(t0 - 60 * step, now - 700 * 86400); rows = []
        try:
            res = "60" if body.res == "240" else body.res; k = a
            while k < t1 + 20 * step:
                b = min(k + (400 if res == "1D" else 2 if res in ("1", "5") else 20) * 86400, now)   # 5 Dec: 5-minute calls in 2-day pieces
                rows += ctb_job().dcx.candles(body.pair, res, k, b); k = b + 1
                if b >= now:
                    break
        except Exception as ex:  # noqa: BLE001
            raise HTTPException(502, f"CoinDCX candles: {str(ex)[:120]}")
        rows = sorted(set(rows))
        if body.res == "240":                                     # 4-hour bars built from 1-hour ones, aligned to 00:00 UTC like the bots
            agg = {}
            for r in rows:
                g = r[0] // 14400 * 14400; o = agg.get(g)
                agg[g] = [g, r[1], r[2], r[3], r[4]] if o is None else [g, o[1], max(o[2], r[2]), min(o[3], r[3]), r[4]]
            rows = [agg[g] for g in sorted(agg)]
        bars = [list(r) for r in rows]
    else:
        raise HTTPException(400, "unknown chart source")
    bars = [b for b in bars if b[0]]
    note = None
    if body.src == "angel" and body.und and not [b for b in bars if t0 <= b[0] <= t1 + 86400]:
        # 5 Dec 2026 (Amritpal's TMPV29DEC26260CE showed "No candles"): Angel gave no 5-minute candles for the option -> the underlying's
        log("bt_chart_empty", exch=body.exch, token=body.token, iv=body.iv, got=len(bars))
        U = {"NIFTY": ("NSE", "99926000"), "BANKNIFTY": ("NSE", "99926009"), "SENSEX": ("BSE", "99919000")}
        und = body.und.upper().strip()
        ex2, tok2 = U.get(und, ("NSE", _tok_of("NSE", f"{und}-EQ") if und else None))
        if tok2:
            try:
                if body.iv == "ONE_DAY":
                    days = max(30, min(400, (now - t0) // 86400 + 40))
                    bars = [[BT.ts_of(x[0]), x[1], x[2], x[3], x[4]] for x in broker.candles_ex(ex2, tok2, days)]
                else:
                    days = max(1, min(30, (now - t0) // 86400 + 1))
                    bars = [[BT.ts_of(x[0]), x[1], x[2], x[3], x[4], x[5] if len(x) > 5 else 0] for x in broker.candles_int(ex2, tok2, "FIVE_MINUTE", days)]
                bars = [b for b in bars if b[0]]
                note = (f"Angel has no candles for this contract, so this is {und} itself"
                        + (" (the entry / stop / exit lines are option prices and sit off this scale)." if body.exch in ("NFO", "BFO") and body.iv != "ONE_DAY" else "."))
            except Exception as ex:  # noqa: BLE001
                note = f"Angel has no candles for this contract, and {und} could not be loaded either: {angel_msg(ex)[:80]}"
        else:
            note = "Angel returned no candles for this contract."
    try:
        ind = BT.indicators(body.ind, bars) if body.ind and not note else None
    except Exception as ex:  # noqa: BLE001
        ind = None; log("bt_ind_error", ind=body.ind, error=str(ex)[:120])
    out = dict(bars=bars, ind=ind, tz="IST", note=note)
    _CHD.append(dict(at=ist_now().strftime("%d %b %H:%M:%S"), src=body.src, exch=body.exch, token=body.token, iv=body.iv, pair=body.pair, res=body.res,
                     und=body.und, t0=t0, t1=t1, got=len(bars), first=bars[0][0] if bars else None, last=bars[-1][0] if bars else None,
                     inwin=len([b for b in bars if t0 <= b[0] <= t1 + 86400]), note=note))
    del _CHD[:-30]
    _BT[key] = (time.time(), out)
    if len(_BT) > 200:
        _BT.clear()
    return out


def _tb_loss_limit_once():
    """4 Dec 2026 (Amritpal "Yes"): Bank Nifty Top Bottom daily loss limit Rs 25,000 -> Rs 40,000 (one full 2% stop at 1 lot ~ Rs 38k), so
    the limit is an emergency brake and the system's own stops decide. Only changes the old default; a value set by hand stays."""
    try:
        pth = os.path.join(_tbdir("bn"), "config.json")
        if os.path.exists(pth):
            c = json.load(open(pth))
            if c.get("max_daily_loss_rs") == 25000:
                c["max_daily_loss_rs"] = 40000; tmp = pth + ".tmp"; json.dump(c, open(tmp, "w"), indent=2); os.replace(tmp, pth)
                log("tb_loss_limit", inst="bn", old=25000, new=40000)
    except Exception as ex:  # noqa: BLE001
        log("tb_loss_limit_error", error=str(ex)[:160])


@app.on_event("startup")
def _start():
    _tb_loss_limit_once()
    if ENV.get("MOCK_BROKER") != "1":
        _risk_cap_once(); _slots_once()
        import threading
        threading.Thread(target=_loop, daemon=True).start()
        threading.Thread(target=_warm_loop, daemon=True).start()
        threading.Thread(target=_tb_loop, daemon=True).start()
        threading.Thread(target=_auto_loop, daemon=True).start()
        _opt_today_load()
        try:
            otr_job().start()
        except Exception as ex:  # noqa: BLE001
            log("opt_trader_error", error=str(ex)[:200])
        try:
            tmcx_job().start()
        except Exception as ex:  # noqa: BLE001
            log("turtle_mcx_error", error=str(ex)[:200])
        for nm in STRD_NAMES:
            try:
                strd_job(nm).start()
            except Exception as ex:  # noqa: BLE001
                log("straddle_error", name=nm, error=str(ex)[:200])
        try:
            condor_job().start()
        except Exception as ex:  # noqa: BLE001
            log("condor_error", error=str(ex)[:200])
        try:
            putmom_job().start()
        except Exception as ex:  # noqa: BLE001
            log("putmom_error", error=str(ex)[:200])
        try:
            ctb_job().start()
        except Exception as ex:  # noqa: BLE001
            log("crypto_tb_error", error=str(ex)[:200])
        try:
            cut_job().start()
        except Exception as ex:  # noqa: BLE001
            log("crypto_ut_error", error=str(ex)[:200])
        try:
            kb_job().start()
        except Exception as ex:  # noqa: BLE001
            log("crypto_kb_error", error=str(ex)[:200])
        try:
            kb4_job().start()
        except Exception as ex:  # noqa: BLE001
            log("crypto_kb4_error", error=str(ex)[:200])
        try:
            st4_job().start()
        except Exception as ex:  # noqa: BLE001
            log("crypto_st4_error", error=str(ex)[:200])
        try:
            ema_job().start()
        except Exception as ex:  # noqa: BLE001
            log("crypto_ema_error", error=str(ex)[:200])
        try:
            sq_job().start()
        except Exception as ex:  # noqa: BLE001
            log("crypto_sq_error", error=str(ex)[:200])
        try:
            j = tbmin_job()
            import tb_min_bt as _tm
            if j.st.get("state") in ("idle", "running", "error") or j.st.get("version", 0) < _tm.VERSION:
                j.start()          # downloads only outside market hours
        except Exception as ex:  # noqa: BLE001
            log("tbmin_error", error=str(ex)[:200])
        try:
            j = tbmcx_job()
            import tb_mcx_min as _tx
            if j.st.get("state") in ("idle", "running", "error") or j.st.get("version", 0) < _tx.VERSION:
                j.start()          # downloads only outside NSE market hours
        except Exception as ex:  # noqa: BLE001
            log("tbmcx_error", error=str(ex)[:200])
        try:
            threading.Thread(target=nind_job().loop, daemon=True).start()      # weekly NSE industry map, outside market hours
        except Exception as ex:  # noqa: BLE001
            log("nse_industry_error", error=str(ex)[:200])
        try:
            j = optbt_job()
            import opt_bt as _ob
            old = ((j.status().get("results") or {}).get("version") or 1) < getattr(_ob, "VERSION", 1)
            if j.st.get("state") in ("idle", "running", "error") or (j.st.get("state") == "done" and old):
                j.start()          # waits for the market to close before it downloads anything
        except Exception as ex:  # noqa: BLE001
            log("optbt_error", error=str(ex)[:200])
        try:
            j = arb_job()
            import arb_bt as _ab
            if j.st.get("state") in ("idle", "running", "error") or ((j.status().get("results") or {}).get("version") or 0) < _ab.VERSION:
                j.start()          # waits for the market to close
        except Exception as ex:  # noqa: BLE001
            log("arb_bt_error", error=str(ex)[:200])
        if ENV.get("RESEARCH_AUTO", "0") == "1":          # 11 Nov 2026: research test removed at Amritpal's request (off unless RESEARCH_AUTO=1)
            try:
                j = research_job()
                import research as _r
                old = (j.status().get("results") or {}).get("version") != getattr(_r, "VERSION", 1)
                if j.st.get("state") in ("idle", "running") or (j.st.get("state") == "done" and old):
                    j.start()          # a new test version re-runs: new days are fetched, then every test is analysed again
            except Exception as ex:  # noqa: BLE001
                log("research_error", error=str(ex)[:200])


if __name__ == "__main__":
    import getpass
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "hash":
        print(make_hash(getpass.getpass("App password: ")))
    elif len(sys.argv) > 1 and sys.argv[1] == "secret":
        print(os.urandom(32).hex())
