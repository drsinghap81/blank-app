"""Monthly iron condor bot - Nifty + Bank Nifty, PAPER always, LIVE only when switched on in the app (4 Dec 2026, Amritpal: "set this
up in the app for auto mode ... browse live market and deploy all condors and book profit loss as per rules ... best roi and lowest
drawdown").

Rules (claude/condor-entry-dte-45-30-15-5-test.md and claude/textbook-condor-management-vs-adjustment-test.md; NSE end-of-day option
prices 2016 - Oct 2026; the lowest-drawdown pair was kept: about +26% a year on ~Rs 1.84 L, worst fall -29%, 9 of 11 years up):
  when    : each MONTHLY expiry, entered once when it is 42-48 calendar days away, between 10:00 and 14:30 IST (checked every minute).
  strikes : SD = at-the-money straddle (CE + PE mid) / 0.8 of that expiry; forward = ATM strike + CE - PE.
            NIFTY     shorts 1.25 SD from the forward (100-point strikes), wings 0.5 SD beyond (rounded to 100).
            BANKNIFTY shorts 1.00 SD (500-point strikes, the liquid ones), wings 0.5 SD beyond (rounded to 500).
  entry   : only if every leg has a two-sided quote with a bid-ask gap <= 8% of its mid and the credit is >= 5% of the max loss (a sanity floor only:
            the backtest median was 15% for Nifty at 1.25 SD and 28% for Bank Nifty).
            Paper fills: sells at the bid, buys at the ask (the cost of crossing the spread is in the record).
  exit    : profit 50% of the credit -> close; loss 2x the credit -> close; 21 days before expiry -> close (whatever the P&L).
            Valued every minute at what closing costs now (shorts at the ask, wings at the bid).
  no adjustments (tested: rolling / butterflies at short or bought strikes added nothing).
LIVE (off by default; app password + typing LIVE): wings are BOUGHT first (limit just over the ask), the shorts are SOLD only after both
wings filled (limit just under the bid); every order is re-priced each minute (3 tries), and if the shorts cannot be sold the wings are
sold back. Exits buy the shorts back first, then sell the wings. There are no stop orders on Angel: the server checks every minute in
market hours and the app's kill switch / square-off closes the legs. Costs in the paper book: 0.3% of the premium per leg per side, STT
0.1% of the sell value, Rs 20 per order."""
import json
import math
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
UNDER = {"NIFTY": dict(ex="NFO", spot="Nifty 50", label="Nifty", k=1.25, wing=0.5, rnd=100, lot=65),
         "BANKNIFTY": dict(ex="NFO", spot="Bank Nifty", label="Bank Nifty", k=1.0, wing=0.5, rnd=500, lot=30)}
# 4 Dec 2026 (Amritpal: "Yes add" - the Nifty put credit spread from claude/tastytrade-all-strategies-test.md, +30%/yr, worst run -28%
# with tasty mechanics): each "book" is one strategy on one index. Condor books keep the index name as their key (old state stays valid).
BOOKS = {"NIFTY": dict(index="NIFTY", kind="condor", label="Nifty condor", sl=2.0),
         "BANKNIFTY": dict(index="BANKNIFTY", kind="condor", label="Bank Nifty condor", sl=2.0),
         "NIFTY_PCS": dict(index="NIFTY", kind="pcs", label="Nifty put spread", d_short=0.30, d_long=0.16, sl=None),
         # 16 Dec 2026 (Amritpal: "Keep all 2,3 in paper and live mode" -> "you can built paper and live both"). Each has its OWN live switch,
         # off until he turns it on (the condors' live switch does not send these).
         # 45-day short straddle / wide strangle, take profit 50%, stop when buying back costs 2x the credit (= a loss of 1x the credit),
         # out at 21 days (claude/straddle-recentre-longer-tenors-test.md: straddle +36k/yr a lot, worst fall -56k; claude/strangle-recentre-
         # tenors-test.md: strangle with strikes 1 straddle-price either side of the forward +25k/yr, worst fall -55k). No adjustments.
         "NIFTY_STR45": dict(index="NIFTY", kind="straddle", label="Nifty 45-day straddle", sl=1.0, own_live=True),
         "NIFTY_STG45": dict(index="NIFTY", kind="strangle", label="Nifty 45-day wide strangle", sl=1.0, width=1.0, own_live=True),
         # monthly Batman (claude/batman-rule-grid-search.md): 18-21 days before the monthly expiry, each side buys 1 option 0.5% in the money,
         # sells 2 at 4% out of the money and buys 1 wing at 7%; hold to expiry. "shift" = once per month, at the 15:10 check, a side whose
         # value change since it was built strays from its delta x Nifty move by 25% of that side's premium is closed and rebuilt at the
         # same distances around the current forward (+24k/yr a set 2012-26, 13 of 15 years up, worst month -24k, worst fall -55k).
         # Two books side by side: with and without the shift. Each side is its own position (C = calls, P = puts).
         "NIFTY_BAT": dict(index="NIFTY", kind="batman", label="Nifty Batman (shift)", sl=None, a=0.005, b=0.04, wing=0.03, shift=0.25, dte=(18, 21), own_live=True),
         "NIFTY_BAT0": dict(index="NIFTY", kind="batman", label="Nifty Batman (no shift)", sl=None, a=0.005, b=0.04, wing=0.03, shift=None, dte=(18, 21), own_live=True),
         # 18 Dec 2026 (Amritpal: "Can't we place ITM ratio spread on both sides" -> put side only, paper first -> "Yes"). The only ratio
         # family that held up out of sample (claude/option-research-and-ratio-grid.md, 2011-18 vs 2019-26): 45 days before the monthly
         # expiry buy 1 at-the-money put (500-point strike nearest the forward), sell 3 puts at the 3rd 500-point strike below that one
         # (about 5-6% out); close the whole thing when Nifty CLOSES at or below the short strike (checked 15:20), else hold to expiry.
         # Test: +3.5 to +5.9% a year of notional out of sample, worst month -6 to -13%, worst fall -7 to -17%; the risk is a gap straight
         # through the shorts (Mar 2020). Risk of a lot shown = the loss at expiry if Nifty ends 5% under the short strike. Paper first.
         "NIFTY_PRT": dict(index="NIFTY", kind="pratio", label="Nifty put ratio 1:3", sl=None, n=3, kth=3, step=500, stress=0.05, own_live=True)}
CFG = dict(dte=(42, 48), start="10:00", stop_entry="14:30", eod="15:20", tp=0.5, sl=2.0, exit_dte=21, max_gap=0.08, min_cr_ml=0.05,
           tick=0.05, margin_lot=dict(NIFTY=60000.0, BANKNIFTY=60000.0, NIFTY_PCS=45000.0, NIFTY_STR45=250000.0, NIFTY_STG45=220000.0,
                                       NIFTY_BAT=60000.0, NIFTY_BAT0=60000.0, NIFTY_PRT=250000.0),   # batman: per side (debit paid + hedged margin)
           max_gap_bat=0.15, shift_at="15:10")
LIM = dict(lots=(1, 10), risk_rs=(1000, 200000))
# 5 Dec 2026 (Amritpal: "stick to condor rules, can trade as per 0.75 percent risk"): textbook strikes and wings unchanged; the size comes
# from the money at risk. Risk of 1 lot = the stop (2x the credit) for the condors, the full max loss for the put spread (no stop).
# lots = the most that fit in risk_rs, capped by the book's lots setting. If even 1 lot is above it, the paper record still opens
# (1 lot) but nothing goes to Angel for that trade. Default Rs 15,000 = 0.75% of the Rs 20 L base.
RISK_RS = 15000.0


def now_ist():
    return datetime.now(IST)


def rnd(v, tick=0.05, up=False):
    n = v / tick
    return round((math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)) * tick, 2)


def _N(z):
    return 0.5 * (1 + math.erf(z / 2 ** .5))


def bs_put(F, K, T, s):
    v = s * math.sqrt(T); d1 = (math.log(F / K) + v * v / 2) / v; d2 = d1 - v
    return K * _N(-d2) - F * _N(-d1)


def put_delta(F, K, T, p):
    """Black-Scholes delta of a put from its own price (implied vol by bisection), forward F, T in years."""
    lo, hi = 0.01, 3.0
    for _ in range(60):
        m = (lo + hi) / 2
        if bs_put(F, K, T, m) > p:
            hi = m
        else:
            lo = m
    v = (lo + hi) / 2 * math.sqrt(T)
    return _N((math.log(F / K) + v * v / 2) / v) - 1


def opt_delta(F, K, T, px, typ):
    """Black-Scholes delta of a call or put from its own price (a call via put-call parity on the forward)."""
    if typ == "CE":
        p = px - (F - K)
        return put_delta(F, K, T, max(p, 0.05)) + 1
    return put_delta(F, K, T, max(px, 0.05))


def monthly(expiries):
    """the last expiry of each month = the monthly contract."""
    out = {}
    for e in expiries:
        out[(e.year, e.month)] = max(out.get((e.year, e.month), e), e)
    return sorted(out.values())


class CondorBot:
    def __init__(self, broker, data_dir, log=None, alert=None):
        self.b = broker; self.dir = data_dir
        self.sp = os.path.join(data_dir, "condor_state.json"); self.hp = os.path.join(data_dir, "condor_hist.jsonl")
        self.mp = os.path.join(data_dir, "condor_mode.json"); self.cp = os.path.join(data_dir, "condor_cfg.json")
        self.log = log or (lambda *a, **k: None); self.alert = alert or (lambda *a, **k: None)
        self.lock = threading.RLock(); self.thread = None; self.last_error = None; self.last_tick = None; self._last_try = {}
        self.c = {n: dict(on=True, lots=1, live=not BOOKS[n].get("own_live")) for n in BOOKS}; self.ask = True; self.risk_rs = RISK_RS; self.room_fn = None; self._load_cfg(); self.st = self._load()

    # ------------------------------------------------------------------ settings / mode / state
    def _load_cfg(self):
        try:
            c = json.load(open(self.cp))
            self.ask = bool(c.get("ask", True))
            self.risk_rs = float(min(LIM["risk_rs"][1], max(LIM["risk_rs"][0], c.get("risk_rs", RISK_RS))))
            for n in BOOKS:
                if n in c:
                    self.c[n]["on"] = bool(c[n].get("on", True))
                    self.c[n]["lots"] = int(min(LIM["lots"][1], max(LIM["lots"][0], c[n].get("lots", 1))))
                    self.c[n]["live"] = bool(c[n].get("live", not BOOKS[n].get("own_live")))
        except Exception:  # noqa: BLE001
            pass

    def set_cfg(self, name, on=None, lots=None, live=None):
        name = str(name).upper()
        if name not in BOOKS:
            raise ValueError("name must be one of " + ", ".join(BOOKS))
        if lots is not None:
            lots = int(lots)
            if not LIM["lots"][0] <= lots <= LIM["lots"][1]:
                raise ValueError(f"lots must be between {LIM['lots'][0]} and {LIM['lots'][1]}")
            self.c[name]["lots"] = lots
        if on is not None:
            self.c[name]["on"] = bool(on)
        if live is not None:
            self.c[name]["live"] = bool(live)
        self._save_cfg(); self.log("condor_cfg", name=name, **self.c[name])
        return self.c[name]

    def _save_cfg(self):
        json.dump(dict(self.c, ask=self.ask, risk_rs=self.risk_rs), open(self.cp, "w"))

    def set_risk(self, rs):
        rs = float(rs)
        if not LIM["risk_rs"][0] <= rs <= LIM["risk_rs"][1]:
            raise ValueError(f"risk per trade must be Rs {LIM['risk_rs'][0]:,} - {LIM['risk_rs'][1]:,}")
        self.risk_rs = rs; self._save_cfg(); self.log("condor_risk", risk_rs=rs); return rs

    @staticmethod
    def lot_risk(book, credit, maxloss, lot1):
        """rupees lost by 1 lot at the rule's exit: the 2x-credit stop (condors) or the max loss (put spread, no stop)."""
        sl = BOOKS[book]["sl"]
        if sl and maxloss is None:                                   # naked straddle / strangle: the stop
            return round(sl * credit * lot1)
        return round(min(sl * credit, maxloss) * lot1 if sl else maxloss * lot1)

    def set_ask(self, on):
        """4 Dec 2026 (Amritpal: "show me payoff graph when it reads the option chain and ask me to deploy"): with ask on, a live
        condor waits for Deploy in the app (paper still opens by itself as the system's record)."""
        self.ask = bool(on); self._save_cfg(); self.log("condor_ask", on=self.ask); return self.ask

    def live_ok(self, book):
        """16 Dec 2026: real orders for a book = the card's Live orders switch AND that book's own live tick (new books start off)."""
        return self.live() and bool(self.c.get(book, {}).get("live", True))

    def live(self):
        try:
            return bool(json.load(open(self.mp)).get("live"))
        except Exception:  # noqa: BLE001
            return False

    def set_live(self, on):
        json.dump(dict(live=bool(on), at=time.time()), open(self.mp, "w"))

    def _load(self):
        try:
            return json.load(open(self.sp))
        except Exception:  # noqa: BLE001
            return dict(pos=[], notes=[], skip={})

    def _save(self):
        tmp = self.sp + ".tmp"; json.dump(self.st, open(tmp, "w")); os.replace(tmp, self.sp)

    def note(self, txt):
        self.st.setdefault("notes", []).append(f"{now_ist():%d %b %H:%M} {txt}"); self.st["notes"] = self.st["notes"][-60:]
        self.log("condor", note=txt)

    # ------------------------------------------------------------------ market data
    def _q(self, toks):
        return self.b.fo_quotes("NFO", [str(t) for t in toks]) or {}

    def _spot(self, name):
        q = self.b.index_quotes() or {}
        return float((q.get(UNDER[name]["spot"]) or {}).get("ltp") or 0)

    @staticmethod
    def _mid(q):
        b, a = q.get("bid") or 0, q.get("ask") or 0
        return (b + a) / 2 if b > 0 and a > 0 else (q.get("ltp") or 0)

    def target_expiry(self, name, today=None, dte=None):
        today = today or now_ist().date(); dte = dte or CFG["dte"]
        for e in monthly(self.b.opt_expiries(name, exchange=UNDER[name]["ex"])):
            if dte[0] <= (e - today).days <= dte[1]:
                return e
        return None

    def atm(self, name, ex):
        """(forward, ATM straddle mid, spot, round strikes) from live quotes of the 6 strikes nearest the index."""
        u = UNDER[name]; s = self._spot(name)
        if not s:
            raise RuntimeError(f"no {u['label']} price")
        ks = [k for k in (self.b.opt_strikes(name, ex, exchange=u["ex"]) or [])]
        if not ks:
            raise RuntimeError(f"no {name} strikes for {ex}")
        R = [k for k in ks if abs(k / u["rnd"] - round(k / u["rnd"])) < 1e-9] or ks
        tok = {}
        for k in sorted(ks, key=lambda k: abs(k - s))[:6]:
            for t in ("CE", "PE"):
                tk = self.b.opt_token(name, ex, k, t, exchange=u["ex"])
                if tk:
                    tok[(k, t)] = tk
        Q = self._q([v[0] for v in tok.values()]); best = None
        for k in {k for k, _ in tok}:
            c, p = Q.get(str((tok.get((k, "CE")) or [None])[0])), Q.get(str((tok.get((k, "PE")) or [None])[0]))
            if c and p and self._mid(c) and self._mid(p):
                g = abs(self._mid(c) - self._mid(p))
                if best is None or g < best[0]:
                    best = (g, k, self._mid(c), self._mid(p))
        if not best:
            raise RuntimeError("no at-the-money prices yet")
        _, k0, c0, p0 = best
        return k0 + c0 - p0, c0 + p0, s, R

    def _legs_quote(self, name, ex, spec, max_gap):
        u = UNDER[name]; legs = {}
        for key, k, t, side, m in spec:
            tk = self.b.opt_token(name, ex, k, t, exchange=u["ex"])
            if not tk:
                raise RuntimeError(f"{k:g} {t} not listed")
            legs[key] = dict(k=k, typ=t, side=side, m=m, token=str(tk[0]), tsym=tk[1])
        Q = self._q([v["token"] for v in legs.values()])
        for key, L in legs.items():
            q = Q.get(L["token"]) or {}; b, a = q.get("bid") or 0, q.get("ask") or 0
            if b <= 0 or a <= 0 or a < b:
                raise RuntimeError(f"{L['tsym']}: no two-sided quote")
            if (a - b) / ((a + b) / 2) > max_gap and a - b > 1.0:
                raise RuntimeError(f"{L['tsym']}: bid-ask gap {(a - b) / ((a + b) / 2) * 100:.0f}% (max {max_gap * 100:.0f}%)")
            L.update(bid=b, ask=a, entry=b if L["side"] < 0 else a)
        return legs

    @staticmethod
    def payoff_min(legs, credit):
        """lowest expiry value (per unit) of the legs + credit: checked at every strike and far beyond both ends."""
        ks = sorted(L["k"] for L in legs.values()); pts = [ks[0] * 0.5] + ks + [ks[-1] * 1.5]
        v = lambda S: credit + sum(L["side"] * L.get("m", 1) * (max(0, S - L["k"]) if L["typ"] == "CE" else max(0, L["k"] - S)) for L in legs.values())  # noqa: E731
        return min(v(S) for S in pts)

    def plan_side(self, book, ex, side):
        """16 Dec 2026: one side of the Batman ("C" or "P") from live quotes: long 0.5% ITM, 2x short 4% OTM, wing 7% OTM (100-pt strikes)."""
        B = BOOKS[book]; name = B["index"]; fwd, stv, s, R = self.atm(name, ex)
        pick = lambda x: min(R, key=lambda k: abs(k - x))  # noqa: E731
        g = 1 if side == "C" else -1; t = "CE" if side == "C" else "PE"
        kl, ks, kw = pick(fwd * (1 - g * B["a"])), pick(fwd * (1 + g * B["b"])), pick(fwd * (1 + g * (B["b"] + B["wing"])))
        if len({kl, ks, kw}) < 3:
            raise RuntimeError(f"strikes collide {kl}/{ks}/{kw}")
        spec = (("L" + side, kl, t, 1, 1), ("S" + side, ks, t, -1, 2), ("W" + side, kw, t, 1, 1))
        legs = self._legs_quote(name, ex, spec, CFG["max_gap_bat"])
        credit = sum(-L["side"] * L["m"] * L["entry"] for L in legs.values())
        T = max(1, (ex - now_ist().date()).days) / 365; mid = lambda L: (L["bid"] + L["ask"]) / 2  # noqa: E731
        d0 = sum(L["side"] * L["m"] * opt_delta(fwd, L["k"], T, mid(L), t) for L in legs.values())
        ml = -self.payoff_min(legs, credit)
        return dict(legs=legs, credit=round(credit, 2), width=None, maxloss=round(max(ml, 0.05), 2), sd=round(stv / 0.8, 1), fwd=round(fwd, 1), spot=round(s, 1),
                    side=side, f0=round(fwd, 1), d0=round(d0, 4), v0=round(sum(L["side"] * L["m"] * mid(L) for L in legs.values()), 2),
                    g=round(sum(L["m"] * mid(L) for L in legs.values()), 2))

    def plan(self, book, ex):
        """the position for this expiry from live quotes -> dict(legs, credit, width, maxloss, sd, fwd) or raises with the reason."""
        B = BOOKS[book]; name = B["index"]; u = UNDER[name]
        if B["kind"] == "pratio":
            fwd, stv, s, R = self.atm(name, ex); st_ = B["step"]
            RR = sorted(k for k in R if abs(k / st_ - round(k / st_)) < 1e-9)
            kl = min(RR, key=lambda k: abs(k - fwd)); below = sorted((k for k in RR if k < kl), reverse=True)
            if len(below) < B["kth"]:
                raise RuntimeError("not enough 500-point strikes below the at-the-money one")
            ks_ = below[B["kth"] - 1]
            if not kl > ks_:
                raise RuntimeError(f"strikes out of order {kl}/{ks_}")
            spec = (("LP", kl, "PE", 1, 1), ("SP", ks_, "PE", -1, B["n"]))
            legs = self._legs_quote(name, ex, spec, CFG["max_gap_bat"])
            credit = sum(-L["side"] * L["m"] * L["entry"] for L in legs.values())
            S5 = ks_ * (1 - B["stress"])
            stress = -(credit + sum(L["side"] * L["m"] * max(0, L["k"] - S5) for L in legs.values()))
            return dict(legs=legs, credit=round(credit, 2), width=None, maxloss=None, naked=True, stress=round(max(stress, 0.05), 2), kshort=ks_,
                        sd=round(stv / 0.8, 1), fwd=round(fwd, 1), spot=round(s, 1))
        if B["kind"] in ("straddle", "strangle"):
            fwd, stv, s, R = self.atm(name, ex); pick = lambda x: min(R, key=lambda k: abs(k - x))  # noqa: E731
            if B["kind"] == "straddle":
                k0 = pick(fwd); spec = (("SP", k0, "PE", -1, 1), ("SC", k0, "CE", -1, 1))
            else:
                spec = (("SP", pick(fwd - B["width"] * stv), "PE", -1, 1), ("SC", pick(fwd + B["width"] * stv), "CE", -1, 1))
            legs = self._legs_quote(name, ex, spec, CFG["max_gap"])
            credit = sum(L["entry"] for L in legs.values())
            return dict(legs=legs, credit=round(credit, 2), width=None, maxloss=None, naked=True, sd=round(stv / 0.8, 1), fwd=round(fwd, 1), spot=round(s, 1))
        s = self._spot(name)
        if not s:
            raise RuntimeError(f"no {u['label']} price")
        ks = [k for k in (self.b.opt_strikes(name, ex, exchange=u["ex"]) or [])]
        if not ks:
            raise RuntimeError(f"no {name} strikes for {ex}")
        R = [k for k in ks if abs(k / u["rnd"] - round(k / u["rnd"])) < 1e-9] or ks
        near = sorted(ks, key=lambda k: abs(k - s))[:6]
        tok = {}
        for k in near:
            for t in ("CE", "PE"):
                tk = self.b.opt_token(name, ex, k, t, exchange=u["ex"])
                if tk:
                    tok[(k, t)] = tk
        Q = self._q([v[0] for v in tok.values()]); best = None
        for k in near:
            c, p = Q.get(str((tok.get((k, "CE")) or [None])[0])), Q.get(str((tok.get((k, "PE")) or [None])[0]))
            if c and p and self._mid(c) and self._mid(p):
                g = abs(self._mid(c) - self._mid(p))
                if best is None or g < best[0]:
                    best = (g, k, self._mid(c), self._mid(p))
        if not best:
            raise RuntimeError("no at-the-money prices yet")
        _, k0, c0, p0 = best; fwd = k0 + c0 - p0; sd = (c0 + p0) / 0.8
        pick = lambda x: min(R, key=lambda k: abs(k - x))  # noqa: E731
        if B["kind"] == "pcs":
            # tasty put credit spread: short the ~30-delta put, buy the ~16-delta put (deltas from each put's own price)
            T = max(1, (ex - now_ist().date()).days) / 365
            cand = [k for k in R if fwd * 0.85 <= k < fwd]; ptok = {}
            for k in cand:
                tk = self.b.opt_token(name, ex, k, "PE", exchange=u["ex"])
                if tk:
                    ptok[k] = tk
            PQ = self._q([v[0] for v in ptok.values()]); D = {}
            for k, tk in ptok.items():
                m = self._mid(PQ.get(str(tk[0])) or {})
                if m > 0:
                    D[k] = abs(put_delta(fwd, k, T, m))
            if len(D) < 2:
                raise RuntimeError("not enough put prices to find the 30 / 16 delta strikes")
            sp = min(D, key=lambda k: abs(D[k] - B["d_short"])); lp = min(D, key=lambda k: abs(D[k] - B["d_long"]))
            if not lp < sp:
                raise RuntimeError(f"put strikes out of order {lp}/{sp}")
            spec = (("LP", lp, "PE", 1), ("SP", sp, "PE", -1))
        else:
            sp, sc = pick(fwd - u["k"] * sd), pick(fwd + u["k"] * sd)
            w = max(u["rnd"], round(u["wing"] * sd / u["rnd"]) * u["rnd"])
            lp, lc = pick(sp - w), pick(sc + w)
            if not (lp < sp < sc < lc):
                raise RuntimeError(f"strikes out of order {lp}/{sp}/{sc}/{lc}")
            spec = (("LP", lp, "PE", 1), ("SP", sp, "PE", -1), ("SC", sc, "CE", -1), ("LC", lc, "CE", 1))
        legs = {}
        for key, k, t, side in spec:
            tk = self.b.opt_token(name, ex, k, t, exchange=u["ex"])
            if not tk:
                raise RuntimeError(f"{k:g} {t} not listed")
            legs[key] = dict(k=k, typ=t, side=side, m=1, token=str(tk[0]), tsym=tk[1])
        Q = self._q([v["token"] for v in legs.values()])
        for key, L in legs.items():
            q = Q.get(L["token"]) or {}; b, a = q.get("bid") or 0, q.get("ask") or 0
            if b <= 0 or a <= 0 or a < b:
                raise RuntimeError(f"{L['tsym']}: no two-sided quote")
            if (a - b) / ((a + b) / 2) > CFG["max_gap"]:
                raise RuntimeError(f"{L['tsym']}: bid-ask gap {(a - b) / ((a + b) / 2) * 100:.0f}% (max {CFG['max_gap'] * 100:.0f}%)")
            L.update(bid=b, ask=a, entry=b if L["side"] < 0 else a)
        credit = sum(-L["side"] * L["entry"] for L in legs.values())
        width = max(legs["SP"]["k"] - legs["LP"]["k"], (legs["LC"]["k"] - legs["SC"]["k"]) if "SC" in legs else 0); ml = width - credit
        if credit <= 0 or ml <= 0 or credit / ml < CFG["min_cr_ml"]:
            raise RuntimeError(f"credit {credit:.1f} is only {credit / max(ml, 1e-9) * 100:.0f}% of the max loss {ml:.1f} (min {CFG['min_cr_ml'] * 100:.0f}%)")
        return dict(legs=legs, credit=round(credit, 2), width=width, maxloss=round(ml, 2), sd=round(sd, 1), fwd=round(fwd, 1), spot=round(s, 1))

    # ------------------------------------------------------------------ loop body
    def open_pos(self, name=None):
        return [p for p in self.st.get("pos", []) if p["status"] == "open" and (name is None or p.get("book", p["name"]) == name)]

    def tick(self):
        with self.lock:
            t = now_ist(); hm = t.strftime("%H:%M"); today = t.date()
            for p in self.open_pos():
                self._manage(p, today, hm)
            for r in list(self.st.get("rebuild", [])):          # a shift's new side that could not be built yet
                if not (CFG["start"] <= hm <= CFG["stop_entry"]) or (date.fromisoformat(r["expiry"]) - today).days < 1:
                    if (date.fromisoformat(r["expiry"]) - today).days < 1:
                        self.st["rebuild"].remove(r)
                    continue
                try:
                    P = self.plan_side(r["book"], date.fromisoformat(r["expiry"]), r["side"])
                    self._open(r["book"], date.fromisoformat(r["expiry"]), P, f"{r['book']}-{r['expiry']}-{r['side']}{r['n']}"); self.st["rebuild"].remove(r)
                except Exception:  # noqa: BLE001
                    pass
            for name in BOOKS:
                if not self.c[name]["on"] or not (CFG["start"] <= hm <= CFG["stop_entry"]):
                    continue
                ex = self.target_expiry(BOOKS[name]["index"], today, BOOKS[name].get("dte"))
                if not ex or any(p.get("book", p["name"]) == name and p["expiry"] == str(ex) for p in self.st.get("pos", [])):
                    continue
                if time.time() - self._last_try.get(name, 0) < 300:        # retry an entry every 5 minutes at most
                    continue
                self._last_try[name] = time.time()
                try:
                    self._enter(name, ex)
                except Exception as ex_:  # noqa: BLE001
                    why = str(ex_)[:160]; sk = self.st.setdefault("skip", {})
                    if sk.get(name) != why:
                        sk[name] = why; self.note(f"{BOOKS[name]['label']} {ex}: not entered yet - {why}")
            self._save()

    def _enter(self, book, ex):
        if BOOKS[book]["kind"] == "batman":
            P = {sd: self.plan_side(book, ex, sd) for sd in ("C", "P")}       # both sides priced first, then both opened
            for sd in ("C", "P"):
                self._open(book, ex, P[sd], f"{book}-{ex}-{sd}")
            return
        self._open(book, ex, self.plan(book, ex), f"{book}-{ex}")

    def _open(self, book, ex, P, pid):
        B = BOOKS[book]; name = B["index"]; u = UNDER[name]
        lot1 = int(self.b.opt_lot(name, ex, exchange=u["ex"]) or u["lot"])
        r1 = round(P["stress"] * lot1) if B["kind"] == "pratio" else self.lot_risk(book, P["credit"], P["maxloss"], lot1); fit = int(self.risk_rs // max(r1, 1))
        lots = max(1, min(self.c[book]["lots"], fit)); qty = lot1 * lots
        p = dict(id=pid, name=name, book=book, kind=B["kind"], label=B["label"], expiry=str(ex), opened=now_ist().strftime("%Y-%m-%d %H:%M"),
                 lot1=lot1, lots=lots, qty=qty, status="open", risk=r1 * lots, risk_lot=r1, risk_cap=self.risk_rs, **P)
        if fit < 1:
            p["over_risk"] = f"1 lot risks Rs {r1:,.0f}, above your Rs {self.risk_rs:,.0f} per trade - paper only"
        if B["kind"] == "batman":
            p["tp"] = None; p["sl"] = None; p["label"] = f"{B['label']} {'calls' if P['side'] == 'C' else 'puts'}"
        elif B["kind"] == "pratio":
            p["tp"] = None; p["sl"] = None
        else:
            p["tp"] = round(CFG["tp"] * p["credit"], 2)
            p["sl"] = round(-B["sl"] * p["credit"], 2) if B["sl"] else round(-p["maxloss"] * 2, 2)       # no stop for the put spread (tasty)
        self.st.setdefault("pos", []).append(p); self.st.setdefault("skip", {}).pop(book, None)
        desc = self.desc(p); cr = p["credit"] * qty
        ml = (f"max loss {p['maxloss']:g} ({p['maxloss'] * qty:,.0f})" if p.get("maxloss") is not None
              else f"no max loss (extra short puts); closed if Nifty closes at {p['kshort']:g}; loss if Nifty ends 5% under it Rs {p['stress'] * qty:,.0f}" if B["kind"] == "pratio"
              else f"no max loss (naked; stop at a loss of {B['sl']:g}x the credit)")
        self.note(f"{p['label']} {ex} (paper): {desc}, {'credit' if cr >= 0 else 'debit'} {abs(p['credit']):g} ({abs(cr):,.0f}), {ml}, "
                  f"{lots} lot{'s' if lots > 1 else ''}; 1 SD {p['sd']:g} pts, forward {p['fwd']:g}")
        lv = self.live_ok(book)
        self.alert(f"{p['label']} opened ({'LIVE' if lv else 'paper'}): {desc} {ex}, {'credit' if cr >= 0 else 'debit'} Rs {abs(cr):,.0f}"
                   + (f", max loss Rs {p['maxloss'] * qty:,.0f}" if p.get("maxloss") is not None else ""), key=f"condor:in:{p['id']}")
        if p.get("over_risk"):
            self.note(f"{p['label']} {ex}: {p['over_risk']}")
            if lv:
                self.alert(f"{p['label']} {ex} NOT sent live - {p['over_risk']}", key=f"condor:risk:{p['id']}")
        elif lv and self.ask:
            p["await_ok"] = True
            self.alert(f"{p['label']} {ex} is ready - open the app to see its payoff and tap Deploy to place it on Angel", key=f"condor:ask:{p['id']}")
        elif lv:
            self._live_enter(p)
        return p

    @staticmethod
    def desc(p):
        L = p["legs"]; order = [k for k in ("LP", "SP", "SC", "LC", "WP", "WC") if k in L] + [k for k in L if k not in ("LP", "SP", "SC", "LC", "WP", "WC")]
        return " / ".join(f"{'buy' if L[k]['side'] > 0 else 'sell'}{' ' + str(L[k].get('m', 1)) + 'x' if L[k].get('m', 1) > 1 else ''} {L[k]['k']:g} {L[k]['typ']}" for k in order)

    def deploy(self, pid):
        """the app's Deploy: place this open paper condor on Angel now (fresh prices; wings first)."""
        with self.lock:
            p = next((x for x in self.open_pos() if x["id"] == pid), None)
            if not p:
                raise ValueError("no open condor with that id")
            if p.get("closing"):
                raise ValueError("this condor is already closing")
            if (p.get("live") or {}).get("on"):
                raise ValueError("already placed on Angel")
            if p.get("over_risk"):
                raise ValueError(p["over_risk"] + " (raise Risk per trade in the card's settings for the next one)")
            dte = (date.fromisoformat(p["expiry"]) - now_ist().date()).days
            if p.get("kind") not in ("batman", "pratio") and dte <= CFG["exit_dte"]:
                raise ValueError(f"only {dte} days to expiry - the rules close condors at {CFG['exit_dte']}")
            p.pop("await_ok", None); self.note(f"{p['id']}: Deploy tapped in the app"); self._live_enter(p); self._save()
            return p

    def skip_live(self, pid):
        with self.lock:
            p = next((x for x in self.open_pos() if x["id"] == pid), None)
            if p and p.pop("await_ok", None):
                p["live_skipped"] = True; self.note(f"{p['id']}: not deployed live (skipped in the app); paper record continues"); self._save()
            return p

    def value(self, p, Q=None):
        """P&L per unit if closed now (shorts bought at the ask, wings sold at the bid), and update leg prices."""
        Q = Q if Q is not None else self._q([L["token"] for L in p["legs"].values()])
        close = 0.0
        for L in p["legs"].values():
            q = Q.get(L["token"]) or {}
            if q.get("ltp"):
                L["bid"] = q.get("bid") or q["ltp"]; L["ask"] = q.get("ask") or q["ltp"]; L["ltp"] = q["ltp"]
            close += L.get("m", 1) * ((L.get("ask") or L["entry"]) if L["side"] < 0 else -(L.get("bid") or L["entry"]))
        return round(p["credit"] - close, 2)

    @staticmethod
    def costs(p, exit_vals=None):
        """paper costs in rupees for the whole position (entry + exit if given)."""
        c = 0.0
        for key, L in p["legs"].items():
            prices = [L["entry"]] + ([exit_vals[key]] if exit_vals and key in exit_vals else [])
            for i, px in enumerate(prices):
                sell = (L["side"] < 0) == (i == 0)
                c += (0.003 * px + (0.001 * px if sell else 0)) * p["qty"] * L.get("m", 1) + 20
        return round(c)

    def _manage(self, p, today, hm):
        try:
            p["spot_now"] = round(self._spot(p["name"]), 1)
        except Exception:  # noqa: BLE001
            pass
        pnl = self.value(p); p["pnl_unit"] = pnl; p["pnl"] = round(pnl * p["qty"] - self.costs(p)); dte = (date.fromisoformat(p["expiry"]) - today).days
        bk = BOOKS.get(p.get("book", p["name"]), {})
        if p.get("kind") == "batman":
            why = "expiry day (15:20)" if dte <= 0 and hm >= CFG["eod"] else self._shift_why(p, bk, today, hm, dte)
        elif p.get("kind") == "pratio":
            why = ("expiry day (15:20)" if dte <= 0 and hm >= CFG["eod"]
                   else f"Nifty at the short strike {p['kshort']:g} (close {p.get('spot_now'):g})" if hm >= CFG["eod"] and p.get("spot_now") and p["spot_now"] <= p["kshort"] else None)
        else:
            why = ("profit target (50% of the credit)" if pnl >= p["tp"] else f"stop (loss {bk.get('sl') or 2:g}x the credit)" if pnl <= p["sl"]
                   else f"{CFG['exit_dte']} days to expiry" if dte <= CFG["exit_dte"] else "expiry day" if dte <= 0 and hm >= CFG["eod"] else None)
        if p.get("live", {}).get("on"):
            # 19 Dec 2026 (audit): p["closing"] = an exit already decided (rule or Square off). If Angel's order book could not be
            # read at that moment, the live exit never started; pass it again until it does.
            self._live_manage(p, why or p.get("closing"))
        if why and not p.get("closing"):
            self._close(p, why)
            if why.startswith("shift"):
                self._reopen(p)
        elif p.get("closing") and self._live_done(p):
            self._finish(p)

    def _shift_why(self, p, B, today, hm, dte):
        """16 Dec 2026: the Batman shift - once a day at 15:10, at most once a month per book: the side's value change since it was built
        vs delta x forward move; a gap >= 25% of the side's premium (both from mid prices) -> close and rebuild this side."""
        if not B.get("shift") or hm < CFG["shift_at"] or dte < 1 or p.get("shift_chk") == str(today):
            return None
        key = f"{p['book']}:{p['expiry']}"
        if self.st.setdefault("shifts", {}).get(key, 0) >= 1:
            return None
        p["shift_chk"] = str(today)
        try:
            f = self.atm(p["name"], date.fromisoformat(p["expiry"]))[0]
        except Exception as ex:  # noqa: BLE001
            self.note(f"{p['id']}: shift check skipped ({str(ex)[:80]})"); return None
        v = sum(L["side"] * L.get("m", 1) * ((L.get("bid", 0) + L.get("ask", 0)) / 2 if L.get("bid") and L.get("ask") else L.get("ltp") or L["entry"]) for L in p["legs"].values())
        dev = abs((v - p["v0"]) - p["d0"] * (f - p["f0"])); lim = B["shift"] * p["g"]
        p["shift_gap"] = round(dev / max(p["g"], 1e-9) * 100, 1)
        if dev < lim:
            return None
        self.st["shifts"][key] = self.st["shifts"].get(key, 0) + 1
        return f"shift: prices strayed from delta by {dev:.0f} pts ({p['shift_gap']:.0f}% of the side's premium, limit {B['shift'] * 100:.0f}%)"

    def _reopen(self, p):
        """rebuild the shifted side at the same distances around the current forward (live too if the old side was live)."""
        ex = date.fromisoformat(p["expiry"]); n = 2 + sum(1 for x in self.st.get("pos", []) if x.get("book") == p["book"] and x["expiry"] == p["expiry"] and x.get("side") == p.get("side")) - 1
        try:
            P = self.plan_side(p["book"], ex, p["side"])
            q = self._open(p["book"], ex, P, f"{p['book']}-{p['expiry']}-{p['side']}{n}")
            q["shifted_from"] = p["id"]
            if (p.get("live") or {}).get("on") and q.pop("await_ok", None):    # the old side was on Angel: the rebuild goes too, no Deploy wait
                self._live_enter(q)
        except Exception as ex_:  # noqa: BLE001
            self.note(f"{p['id']}: shift closed this side but the new one could not be built ({str(ex_)[:100]}) - retry at the next check")
            self.st.setdefault("rebuild", []).append(dict(book=p["book"], expiry=p["expiry"], side=p["side"], n=n))

    def _close(self, p, why):
        p["closing"] = why; p["exit"] = {k: (L.get("ask") if L["side"] < 0 else L.get("bid")) or L["entry"] for k, L in p["legs"].items()}
        p["exit_at"] = now_ist().strftime("%Y-%m-%d %H:%M")
        if self._live_done(p):
            self._finish(p)

    def _finish(self, p):
        p["status"] = "closed"; p["pnl_unit"] = round(p["credit"] - sum(L.get("m", 1) * (p["exit"][k] if L["side"] < 0 else -p["exit"][k]) for k, L in p["legs"].items()), 2)
        p["pnl"] = round(p["pnl_unit"] * p["qty"] - self.costs(p, p["exit"]))
        h = {k: p.get(k) for k in ("id", "name", "book", "label", "expiry", "opened", "exit_at", "closing", "qty", "lots", "credit", "maxloss", "width", "pnl", "pnl_unit", "sd")}
        h["strikes"] = {k: L["k"] for k, L in p["legs"].items()}
        lv = p.get("live") or {}
        if lv.get("on"):
            h["live_pnl"] = self.live_pnl(p)
        with open(self.hp, "a") as f:
            f.write(json.dumps(h) + "\n")
        msg = f"{p.get('label') or UNDER[p['name']]['label'] + ' condor'} {p['expiry']}{(' ' + p['side']) if p.get('side') else ''} closed - {p['closing']}: paper {'+' if p['pnl'] >= 0 else '-'}Rs {abs(p['pnl']):,}"
        if h.get("live_pnl") is not None:
            msg += f", LIVE {'+' if h['live_pnl'] >= 0 else '-'}Rs {abs(h['live_pnl']):,} (before charges)"
        self.note(msg); self.alert(msg, key=f"condor:out:{p['id']}")

    # ------------------------------------------------------------------ live (Angel)
    def _om(self):
        try:
            return self.b.order_map()
        except Exception as ex:  # noqa: BLE001
            self.last_error = f"order book: {str(ex)[:120]}"; return None

    def _cancel(self, oid):
        if oid:
            try:
                self.b.cancel_order(oid, "NORMAL")
            except Exception:  # noqa: BLE001
                pass

    def _send(self, p, key, side, bump=0.01):
        """one order for a leg at a price that crosses the spread a little (BUY over the ask, SELL under the bid)."""
        L = p["legs"][key]; x = p["live"]["legs"][key]
        q = (self._q([L["token"]]).get(L["token"]) or {})
        ref = (q.get("ask") if side == "BUY" else q.get("bid")) or q.get("ltp") or L["entry"]
        px = rnd(ref * (1 + bump), up=True) if side == "BUY" else rnd(max(CFG["tick"], ref * (1 - bump)))
        try:
            # 10 Dec 2026: CARRYFORWARD - condor legs are held for weeks; INTRADAY legs would be squared off by Angel at the close
            q_ = p["qty"] * L.get("m", 1) - int(x.get("got") or 0)       # 19 Dec 2026 (audit): only what earlier orders did not fill
            x["oid"] = self.b.nfo_order(exchange="NFO", tsym=L["tsym"], token=L["token"], side=side, qty=q_, price=px, product="CARRYFORWARD")
            x.update(side_now=side, px=px, sent=time.time(), tries=x.get("tries", 0) + 1, err=None)
        except Exception as ex:  # noqa: BLE001
            x.update(err=str(ex)[:140], sent=time.time(), tries=x.get("tries", 0) + 1, oid=None)

    def _live_enter(self, p):
        lv = p["live"] = dict(on=True, stage="wings", legs={k: dict(state="none") for k in p["legs"]})
        need = CFG["margin_lot"][p.get("book", p["name"])] * p["lots"]
        if self.room_fn:                    # 5 Dec 2026: the app's F&O room (SEBI cash half + your pledge budget, expiry buffer)
            try:
                room = float(self.room_fn())
                if room < need:
                    lv.update(on=False, why=f"margin room Rs {room:,.0f} < about Rs {need:,.0f} needed (cash half / pledge budget in Auto)")
                    self.note("LIVE not sent - " + lv["why"]); self.alert(f"{p.get('label', p['name'])} NOT sent live - {lv['why']}", key=f"condor:room:{p['id']}")
                    return
            except Exception as ex:  # noqa: BLE001
                self.note(f"margin room check failed ({str(ex)[:80]}) - Angel's own check applies")
        try:
            acc = self.b.account(); rm = acc.get("rms") or {}
            free = rm.get("availablelimitmargin") or rm.get("net") or acc.get("net") or 0
            need = CFG["margin_lot"][p.get("book", p["name"])] * p["lots"]
            if free and free < need:
                lv.update(on=False, why=f"margin: Angel shows Rs {free:,.0f} free, about Rs {need:,.0f} needed")
                self.note("LIVE not sent - " + lv["why"]); self.alert(f"{p.get('label', p['name'])} NOT sent live - {lv['why']}", key=f"condor:mg:{p['id']}")
                return
        except Exception as ex:  # noqa: BLE001
            self.note(f"margin check failed ({str(ex)[:80]}) - sending anyway, Angel checks margin itself")
        for k in self._longs(p):
            lv["legs"][k]["state"] = "buying"; self._send(p, k, "BUY")
        self.note(f"LIVE {p['id']}: wing buy orders sent ({', '.join(p['legs'][k]['tsym'] for k in self._longs(p))})")

    @staticmethod
    def _longs(p):
        return [k for k, L in p["legs"].items() if L["side"] > 0]

    @staticmethod
    def _shorts(p):
        return [k for k, L in p["legs"].items() if L["side"] < 0]

    def _live_manage(self, p, why):
        lv = p["live"]; om = self._om()
        if om is None:
            return
        now = time.time()
        for k, x in lv["legs"].items():
            if x["state"] in ("buying", "selling", "closing"):
                o = om.get(x.get("oid")) or {}; s = str(o.get("status", "")).lower()
                if s == "complete":
                    px = float(o.get("avg") or x.get("px") or 0); x["got"] = 0
                    if x["state"] == "buying":
                        x.update(state="long", fill_in=px)
                    elif x["state"] == "selling":
                        x.update(state="short", fill_in=px)
                    else:
                        x.update(state="done", fill_out=px)
                    self.note(f"LIVE {p['id']} {k}: {x['state']} at {px:g}")
                elif s == "rejected" or not x.get("oid") or now - x.get("sent", now) > 60:
                    if x.get("oid") and s != "rejected":
                        self._cancel(x["oid"])
                        o2 = (self._om() or {}).get(x["oid"]) or {}
                        if str(o2.get("status", "")).lower() == "complete":     # 19 Dec 2026 (audit): it filled while being cancelled
                            om[x["oid"]] = o2; continue                          # booked as filled on the next pass
                        x["got"] = int(x.get("got") or 0) + int(o2.get("filled") or 0)
                    if x["state"] != "closing" and x.get("tries", 0) >= 3:
                        x["state"] = "failed"; self.note(f"LIVE {p['id']} {k}: not filled ({x.get('err') or s or 'timeout'})")
                    else:
                        if x["state"] == "closing" and x.get("tries", 0) >= 8:   # 19 Dec 2026 (audit): keep trying, never stop
                            self.alert(f"{p['id']} {k}: Angel has not filled the exit after {x['tries']} tries - still re-pricing every minute; CHECK ANGEL",
                                       key=f"condor:stuck:{p['id']}:{k}:{int(now // 600)}")
                        self._send(p, k, x["side_now"], min(0.10, 0.01 + 0.01 * x.get("tries", 0)))
        L = lv["legs"]
        LO, SH = self._longs(p), self._shorts(p)
        if lv["stage"] == "wings":
            if all(L[k]["state"] == "long" for k in LO):
                lv["stage"] = "shorts"
                for k in SH:
                    L[k]["state"] = "selling"; self._send(p, k, "SELL")
                self.note(f"LIVE {p['id']}: wings filled, short sells sent")
            elif any(L[k]["state"] == "failed" for k in LO):
                self._live_abort(p, "a wing did not fill")
        elif lv["stage"] == "shorts":
            if all(L[k]["state"] == "short" for k in SH):
                lv["stage"] = "open"; self.note(f"LIVE {p['id']}: condor open on Angel")
                self.alert(f"{p['id']} condor open on Angel (LIVE)", key=f"condor:liveopen:{p['id']}")
            elif any(L[k]["state"] == "failed" for k in SH):
                self._live_abort(p, "a short did not sell")
        if why and lv["stage"] in ("open", "shorts", "wings") and not lv.get("exiting"):
            lv["exiting"] = why; lv["stage"] = "exit_shorts"
            for k in SH:
                if L[k]["state"] == "short":
                    L[k].update(state="closing", tries=0); self._send(p, k, "BUY", 0.02)
                elif L[k]["state"] == "selling":
                    self._cancel(L[k].get("oid")); L[k]["state"] = "cancelled"
            for k in LO:
                if L[k]["state"] == "buying":
                    self._cancel(L[k].get("oid")); L[k]["state"] = "cancelled"
        if lv["stage"] == "exit_shorts" and all(L[k]["state"] in ("done", "cancelled", "failed", "none") for k in SH):
            lv["stage"] = "exit_wings"
            for k in LO:
                if L[k]["state"] == "long":
                    L[k].update(state="closing", tries=0); self._send(p, k, "SELL", 0.02)

    def _live_abort(self, p, why):
        lv = p["live"]; lv["aborted"] = why; lv["exiting"] = "aborted: " + why; lv["stage"] = "exit_shorts"
        for k, x in lv["legs"].items():
            if x["state"] in ("buying", "selling"):
                self._cancel(x.get("oid"))
                o = (self._om() or {}).get(x.get("oid")) or {}
                full = p["qty"] * p["legs"][k].get("m", 1)
                got = full if str(o.get("status", "")).lower() == "complete" else int(x.get("got") or 0) + int(o.get("filled") or 0)
                if got > 0:                     # 19 Dec 2026 (audit): it (partly) filled while being cancelled - it is closed too
                    # "got" for the closing order = the part NOT held, so _send closes exactly what was filled
                    x.update(state="long" if x["state"] == "buying" else "short", fill_in=float(o.get("avg") or x.get("px") or 0), got=full - got)
                else:
                    x["state"] = "cancelled"
            if x["state"] == "short":
                x.update(state="closing", tries=0); self._send(p, k, "BUY", 0.02)
        self.note(f"LIVE {p['id']} aborted - {why}; filled legs are being closed")
        self.alert(f"{p['id']} condor LIVE aborted: {why} - any filled leg is being closed", key=f"condor:ab:{p['id']}")

    def _live_done(self, p):
        lv = p.get("live") or {}
        if not lv.get("on"):
            return True
        return all(x["state"] in ("done", "cancelled", "failed", "none") for x in lv["legs"].values())

    def live_pnl(self, p):
        lv = p.get("live") or {}; out = 0.0
        for k, x in (lv.get("legs") or {}).items():
            if x.get("fill_in") is None:
                continue
            L = p["legs"][k]; o = x.get("fill_out") if x.get("fill_out") is not None else (L.get("ltp") or x["fill_in"])
            out += (o - x["fill_in"]) * L["side"] * p["qty"] * L.get("m", 1)
        return round(out)

    # ------------------------------------------------------------------ 7 Dec 2026: adopt condors / put spreads placed by hand
    @staticmethod
    def _exp(v):
        for f in ("%d%b%Y", "%Y-%m-%d", "%d-%b-%Y", "%d%b%y"):
            try:
                return datetime.strptime(str(v).strip().upper() if "%b" in f else str(v).strip(), f).date()
            except Exception:  # noqa: BLE001
                continue
        return None

    def adoptable(self):
        """Amritpal: "Are condors which are already in angel will be managed too" -> "Yes". Option legs on Angel that no bot record owns,
        grouped by index + expiry, recognised as an iron condor (short put + lower long put + short call + higher long call) or a put
        credit spread (short put + lower long put), equal quantities. Credit = Angel's average prices."""
        mine = {str(x.get("tsym")) for p in self.open_pos() for x in [p["legs"][k] for k in p["legs"]] if (p.get("live") or {}).get("on")}
        G = {}
        for q in self.b.fo_positions() or []:
            nm = str(q.get("name") or "").upper()
            if q.get("exchange") != "NFO" or nm not in UNDER or q.get("opt") not in ("CE", "PE") or not q.get("strike") or str(q.get("tsym")) in mine:
                continue
            ex = self._exp(q.get("expiry"))
            if ex:
                G.setdefault((nm, ex), []).append(q)
        out = []
        for (nm, ex), L in G.items():
            P = sorted([q for q in L if q["opt"] == "PE"], key=lambda q: q["strike"]); C = sorted([q for q in L if q["opt"] == "CE"], key=lambda q: q["strike"])
            sp = [q for q in P if q["netqty"] < 0]; lp = [q for q in P if q["netqty"] > 0]; sc = [q for q in C if q["netqty"] < 0]; lc = [q for q in C if q["netqty"] > 0]
            why = None; kind = None
            if len(sp) == 1 and len(lp) == 1 and len(sc) == 1 and len(lc) == 1 and lp[0]["strike"] < sp[0]["strike"] < sc[0]["strike"] < lc[0]["strike"]:
                kind = "condor"; legs = dict(LP=lp[0], SP=sp[0], SC=sc[0], LC=lc[0])
            elif len(sp) == 1 and len(lp) == 1 and not C and lp[0]["strike"] < sp[0]["strike"]:
                kind = "pcs"; legs = dict(LP=lp[0], SP=sp[0])
            else:
                legs = {}; why = "not a 4-leg iron condor or a 2-leg put credit spread (" + ", ".join(f"{'+' if q['netqty'] > 0 else ''}{q['netqty']} {q['strike']:g}{q['opt']}" for q in L) + ")"
            qs = {abs(int(q["netqty"])) for q in legs.values()}
            if legs and len(qs) != 1:
                why = "the legs have different quantities"; legs = {}
            book = ("NIFTY_PCS" if kind == "pcs" else nm) if kind else None
            if kind == "pcs" and nm != "NIFTY":
                why = "the bot runs put spreads on Nifty only"; book = None
            r = dict(key=f"{nm}:{ex}", name=nm, expiry=str(ex), kind=kind, book=book, why=why,
                     legs={k: dict(k=q["strike"], typ=q["opt"], side=1 if q["netqty"] > 0 else -1, tsym=q["tsym"], token=str(q.get("token") or ""), entry=round(float(q.get("avg") or 0), 2),
                               ltp=q.get("ltp")) for k, q in legs.items()})
            if legs:
                qty = qs.pop(); lot1 = int(legs["SP"].get("lotsize") or UNDER[nm]["lot"])
                credit = sum(-x["side"] * x["entry"] for x in r["legs"].values())
                width = max(r["legs"]["SP"]["k"] - r["legs"]["LP"]["k"], (r["legs"]["LC"]["k"] - r["legs"]["SC"]["k"]) if "SC" in r["legs"] else 0)
                r.update(qty=qty, lot1=lot1, lots=max(1, qty // lot1), credit=round(credit, 2), width=width, maxloss=round(width - credit, 2),
                         dte=(ex - now_ist().date()).days)
                if credit <= 0:
                    r["why"] = "the legs show no credit (check the average prices on Angel)"
            out.append(r)
        return out

    def adopt(self, key):
        with self.lock:
            A = next((r for r in self.adoptable() if r["key"] == key), None)
            if not A:
                raise ValueError("no un-managed condor / put spread on Angel with that index and expiry")
            if A.get("why"):
                raise ValueError(A["why"])
            if any(p.get("book", p["name"]) == A["book"] and p["expiry"] == A["expiry"] and (p.get("live") or {}).get("on") for p in self.open_pos()):
                raise ValueError("the bot already has a live position for that book and expiry")
            B = BOOKS[A["book"]]
            # a paper record of the bot's own for this book + expiry is replaced by the adopted (real) one
            self.st["pos"] = [p for p in self.st.get("pos", []) if not (p["status"] == "open" and p.get("book", p["name"]) == A["book"] and p["expiry"] == A["expiry"])]
            p = dict(id=f"ADOPT-{A['book']}-{A['expiry']}", name=A["name"], book=A["book"], kind=A["kind"], label=B["label"] + " (adopted)", expiry=A["expiry"],
                     opened=now_ist().strftime("%Y-%m-%d %H:%M"), lot1=A["lot1"], lots=A["lots"], qty=A["qty"], status="open", adopted=True,
                     legs={k: dict(v) for k, v in A["legs"].items()}, credit=A["credit"], width=A["width"], maxloss=A["maxloss"], sd=None, fwd=None)
            p["risk_lot"] = self.lot_risk(A["book"], A["credit"], A["maxloss"], A["lot1"]); p["risk"] = p["risk_lot"] * A["lots"]
            p["tp"] = round(CFG["tp"] * p["credit"], 2)
            p["sl"] = round(-B["sl"] * p["credit"], 2) if B["sl"] else round(-p["maxloss"] * 2, 2)
            p["live"] = dict(on=True, stage="open", adopted=True,
                             legs={k: dict(state="long" if L["side"] > 0 else "short", fill_in=L["entry"]) for k, L in p["legs"].items()})
            self.st.setdefault("pos", []).append(p)
            desc = self.desc(p)
            msg = (f"{B['label']} {p['expiry']} ADOPTED from Angel: {desc}, {p['qty']} qty, credit {p['credit']:g} (Rs {p['credit'] * p['qty']:,.0f}). "
                   f"Exits from now: profit {p['tp']:g} a unit (50%)" + (f", stop at a loss of {-p['sl']:g} a unit (2x credit)" if B["sl"] else ", no stop (put spread)")
                   + f", close at {CFG['exit_dte']} days to expiry.")
            self.note(msg); self.alert(msg, key=f"condor:adopt:{p['id']}"); self.log("condor_adopt", id=p["id"], qty=p["qty"], credit=p["credit"])
            if (date.fromisoformat(p["expiry"]) - now_ist().date()).days <= CFG["exit_dte"]:
                self.note(f"{p['id']}: already inside {CFG['exit_dte']} days - the rules close it at the next check")
            self._save()
            return p

    # ------------------------------------------------------------------ app actions
    def flat_all(self, why="square-off from the app", name=None):
        with self.lock:
            for p in self.open_pos(name):
                try:
                    self.value(p)
                except Exception:  # noqa: BLE001
                    pass
                if p.get("live", {}).get("on"):
                    self._live_manage(p, why)
                if not p.get("closing"):
                    self._close(p, why)
            self._save()

    def kill_handover(self, why):
        """the app's kill switch / square-off closes Angel positions itself: stop managing the live legs, close the paper books."""
        with self.lock:
            self._handed = (time.time(), self.contracts())
            for p in self.open_pos():
                for k, x in ((p.get("live") or {}).get("legs") or {}).items():
                    if x["state"] in ("buying", "selling", "closing"):
                        x["state"] = "cancelled"
                    elif x["state"] in ("long", "short"):
                        x.update(state="done", fill_out=p["legs"][k].get("ltp"))
                if not p.get("closing"):
                    self._close(p, why)
                elif self._live_done(p):
                    self._finish(p)
            self.note(f"{why}: live legs handed to the app's square-off"); self._save()

    def contracts(self):
        out = []
        for p in self.open_pos():
            for k, x in ((p.get("live") or {}).get("legs") or {}).items():
                if x["state"] in ("long", "short", "buying", "selling", "closing"):
                    out.append(p["legs"][k]["tsym"])
        h = getattr(self, "_handed", None)
        if h and time.time() - h[0] < 300:
            out += [t for t in h[1] if t not in out]
        return out

    # ------------------------------------------------------------------ loop
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._loop, daemon=True); self.thread.start()

    def _loop(self):
        while True:
            t = now_ist()
            if t.weekday() < 5 and (9, 16) <= (t.hour, t.minute) <= (15, 29):
                try:
                    self.tick(); self.last_tick = t.strftime("%H:%M:%S"); self.last_error = None
                except Exception as ex:  # noqa: BLE001
                    self.last_error = str(ex)[:200]; self.log("condor_error", error=self.last_error)
                time.sleep(60)
            else:
                time.sleep(60)

    def history(self):
        H = []
        try:
            for line in open(self.hp):
                try:
                    H.append(json.loads(line))
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
        out = {}
        for n in list(BOOKS) + ["ALL"]:
            P = [h["pnl"] for h in H if n == "ALL" or h.get("book", h["name"]) == n]
            eq = pk = dd = 0
            for x in P:
                eq += x; pk = max(pk, eq); dd = min(dd, eq - pk)
            out[n] = dict(trades=len(P), pnl=sum(P), wins=sum(x > 0 for x in P), worst=min(P) if P else 0, max_dd=dd)
        out["live"] = sum(h.get("live_pnl") or 0 for h in H)
        out["rows"] = H[-24:][::-1]
        return out

    def status(self):
        nxt = {}
        for n in BOOKS:
            try:
                dw = BOOKS[n].get("dte") or CFG["dte"]
                ex = self.target_expiry(BOOKS[n]["index"], dte=dw)
                if not ex:
                    E = [e for e in monthly(self.b.opt_expiries(BOOKS[n]["index"], exchange="NFO")) if (e - now_ist().date()).days > dw[1]]
                    ex2 = E[0] if E else None
                    nxt[n] = dict(window=False, next=str(ex2) if ex2 else None,
                                  opens=str(ex2 - timedelta(days=dw[1])) if ex2 else None)
                else:
                    nxt[n] = dict(window=True, next=str(ex))
            except Exception:  # noqa: BLE001
                nxt[n] = {}
        return dict(live=self.live(), ask=self.ask, risk_rs=self.risk_rs, cfg=self.c, books={k: dict(label=v["label"], kind=v["kind"], index=v["index"], stop=bool(v["sl"]), sl=v["sl"], own_live=bool(v.get("own_live")),
                                                                                        shift=v.get("shift"), dte=v.get("dte") or CFG["dte"]) for k, v in BOOKS.items()}, under={n: dict(label=u["label"], k=u["k"], wing=u["wing"], rnd=u["rnd"]) for n, u in UNDER.items()},
                    rules=dict(dte=CFG["dte"], start=CFG["start"], stop_entry=CFG["stop_entry"], tp=CFG["tp"], sl=CFG["sl"], exit_dte=CFG["exit_dte"],
                               max_gap=CFG["max_gap"], min_cr_ml=CFG["min_cr_ml"]),
                    open=self.open_pos(), windows=nxt, skip=self.st.get("skip", {}), notes=self.st.get("notes", [])[-20:],
                    last_tick=self.last_tick, last_error=self.last_error, running=bool(self.thread and self.thread.is_alive()), history=self.history())
