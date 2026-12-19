"""5-minute ATM option trader - PAPER always, LIVE only when switched on in the app (18 Nov 2026, Amritpal: "create a provision for
paper trade and also live trade in the app"; his choices: 5 EMA trail + PCR + BB, 1 lot, max 3 open, indices + top 30 liquid).

Rules (claude/option-rsi60-basket-test.md, best version):
  universe : NIFTY, BANKNIFTY (FINNIFTY, MIDCPNIFTY dropped 3 Dec 2026: never liquid enough to go live) + the 30 stocks with the most ATM option contracts traded (nightly optscan.json);
             their ATM CE and PE of the chosen monthly expiry (68 contracts), 5-minute candles from Angel every 5 minutes.
  signal   : on a COMPLETED 5-minute candle of an option - RSI(14) crosses above 60, the candle closes above its upper Bollinger band
             (20, 2), the option is above its session VWAP and the other option is below its own; CE only while Nifty AND Bank Nifty
             are both up on the day (put-call parity of their ATM options), PE only while both are down; the stock's PCR fifth
             (previous evening) agrees: CE needs 4-5, PE needs 1-2; not 11:00-14:30, not after 15:00.
  entry    : buy STOP-LIMIT just above the signal candle's high (limit 1% above the trigger), valid for the next 3 candles;
             cancelled if a candle breaks the signal low first.
  stop     : the signal candle's low (at least 3% under the entry) - a stop-limit sell is placed on Angel right after the fill.
  exit     : 26 Nov 2026 (Amritpal: "for option trader put 2 ATR stop loss"; claude/option-exit-rules-test, 25 + 20 Nov: 2 ATR trail
             +Rs 5,590 vs 5 EMA -Rs 23,861 on 30 trades): the stop trails 2 x ATR(14, 5-min) under the highest high since the fill,
             raised after each completed candle (never lowered); the Angel stop order is moved up with it. Or 15:15 - limit sell 2%
             under the last price (re-priced if unfilled). CFG exit="ema5" restores the old close-below-5-EMA exit.
  limits   : 1 lot, at most 3 positions open (pending buys count), stop for the day after -Rs 10,000 (paper P&L), "Stop today" button.
Paper and live share one book: every trade is simulated on the candles (paper result); when LIVE is on the same trade is also sent
to Angel and its real fills are recorded beside the paper prices. Live is off by default; switching it on needs the app password."""
import json
import math
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
CFG = dict(max_open=3, lots=1, day_loss=10000.0, lull=("11:00", "14:30"), last_entry="15:00", eod="15:15", trig_bars=3,
           limit_pct=0.01, top=30, tick=0.05, asx_metal=0.005, exit="ema5_half1", restop_pct=0.01, skip_idx=("FINNIFTY", "MIDCPNIFTY"),
           liq_gate=False, max_spread=1.2, pool=60, exit_mid_secs=20, mid_entry_spread=1.0, mid_entry_secs=15, mid_entry_tries=6)
# 16 Dec 2026 (Amritpal: "option buying order will be placed mid of the bid ask if spread is more"): when the contract's spread is over
# mid_entry_spread % at the signal, no stop-limit goes to Angel; the app watches the live quote (every 5 s) and once the price trades at
# the trigger it places a LIMIT buy in the middle of bid / ask, then every mid_entry_secs steps it half way to the ask, then the ask -
# never above the trade's limit (trigger + 1%), at most mid_entry_tries re-prices. Paper fills are unchanged.
# 16 Dec 2026 (Amritpal: "Remember we need high beta stocks" + "There must be stocks with highly liquid options"; spreads measured
# every 5 minutes showed ~60 stocks under 1% and the old 40%-pass list dropping cheap names like TCS / BSE / M&M on the 2-lot depth
# rule): the daily stock list = the `pool` most-traded stock options whose median spread (last 10 days, 3+ days seen) is at most
# max_spread %, then the `top` with the biggest average daily move of the underlying (high beta). Stocks never measured stay eligible.
# Exits ("a broker said put the order in the middle of the bid-ask spread"): the first live sell goes at the MID of bid / ask and waits
# exit_mid_secs; then the best bid, then 1 tick lower each minute, as before.
# 16 Dec 2026 (Amritpal, after BAJAJFINSV / LICI / RBLBANK / HDFCBANK PE stayed paper on the liquidity check and three made money:
# "Please revert that check it's missing profitable trades"): liq_gate False = every signal goes live; the check still runs and its
# answer is kept on the trade (liq_note) so live slippage can be compared by liquidity later. True = the 1 Dec gate.
# 27 Nov 2026 (Amritpal: "Yes, but start with 2 lots and book 1 lot at 1R"; option backtest v15, 304 trades: the 5-EMA close beat the
# 2 ATR trail, +2.0% vs +1.1% of premium a trade): exit "ema5_half1" = with 2+ lots, sell half the lots at entry + 1R (R = entry - first
# stop), move the rest's stop to the entry, then out on a 5-minute close below the 5 EMA (or the stop, or 15:15). With 1 lot: 5 EMA only.
# "atr2" (26 Nov) is still available.
# 20 Nov 2026 (Amritpal "Yes" after tools/research/asx_metal_filter.py, 2016-26, 12 metal F&O stocks, 32k stock-days): when ASX
# 200 Materials lags the ASX 200 by > 0.5% that day, Indian metal stocks rose open->close on only 38% of days (avg -0.49%); when it
# leads by > 0.5%, 52% (+0.18%) vs 45% (-0.12%) on all days. So: no CE on a metal stock on a weak-ASX-materials day, no PE on a strong one.
# 1 Dec 2026 (Amritpal, BANKNIFTY 29 Dec 63300 CE: bought 2,049.35 at the 1% cap over a 2,029.05 trigger, paper exit 1,940 at 09:45,
# real sell 1,852.17 hours later - Rs 6,500 of the Rs 11,830 loss was execution; "Yes do it, I also suggest go with nearest whole
# number like 63500 or 63000"):
#   strike  : before the open each underlying's strike = the one with the most open interest (CE + PE) among the nightly ATM strike,
#             its neighbours and the nearest ROUND strike (BANKNIFTY 500s, NIFTY / FINNIFTY / MIDCPNIFTY 100s, stocks the roundest
#             strike within one step); ties go to the round one.
#   entry   : the live order is only sent when the contract is liquid at the signal - bid-ask spread <= 0.5% of the premium (indices)
#             or <= max(1 tick, 1.5%) (stocks; 1% until 2 Dec 2026), (indices: at least 2x our order across the top 5 bid and ask levels, from 4 Dec 2026; stocks: 2 lots at the best bid and ask), 50 / 20 lots traded today, premium >= Rs 5
#             for stocks - and the stop (signal low) is within 6% (indices) / 8% (stocks) of the trigger. Otherwise the trade stays a
#             paper record marked "skip_live" (it does not take a slot or count to the daily stop).
#   exit    : the live sell goes at the best bid, re-priced every minute (1 tick lower each time, never under 95% of the stop) until
#             Angel fills it; a push alert if Angel still holds it 2 minutes after the paper exit. The 1R half-booking sells the same way.
#   stocks  : each contract's spread / depth is recorded every 5 minutes; a stock whose options passed the check in under 40% of
#             the checks over its last 10 days (3+ days seen) is left out of the next day's list (the next most-traded stock comes in).
# 1 Dec 2026 (SWIGGY 180 CE: after the 1R booking the rest had no stop on Angel): while a live lot is held, every 20 s the app checks
#             its stop order is working on Angel; missing / rejected -> Angel's reason, placed again (2 tries) and a push alert.
# 4 Dec 2026 (Amritpal: "Why live orders not triggered" - NIFTY 1/1 and BANKNIFTY 4/2 lots at the best bid / ask failed the 5-lot
# rule; it failed ~99% of checks): index depth = quantity across the top 5 levels, at least depth5_x times our order on each side.
LIQ = dict(index=dict(spread=0.005, depth_lots=0, depth5_x=2, vol_lots=50, min_prem=0.0, stop_cap=0.06),
           stock=dict(spread=0.015, depth_lots=2, vol_lots=20, min_prem=5.0, stop_cap=0.08))
ROUND = {"BANKNIFTY": 500, "NIFTY": 100, "FINNIFTY": 100, "MIDCPNIFTY": 100}
METALS = {"TATASTEEL", "HINDALCO", "JSWSTEEL", "SAIL", "VEDL", "NMDC", "NATIONALUM", "JINDALSTEL", "HINDZINC", "COALINDIA", "JSL",
          "HINDCOPPER", "APLAPOLLO", "NIFTYMETAL"}


def liq_cat(why):
    """the liquidity check's answer as one word: ok, spread, depth, volume, premium, quote, stop."""
    if why is None:
        return "ok"
    w = str(why)
    return ("spread" if w.startswith("spread") else "depth" if w.startswith("thin book") else "volume" if w.startswith("only ")
            else "premium" if w.startswith("premium") else "stop" if w.startswith("stop") else "quote")


def asx_clue(cache={}):
    """ASX 200 Materials minus ASX 200, today's % change so far (Yahoo). Cached 10 minutes. None if unavailable."""
    import urllib.request
    now = time.time()
    if cache.get("at") and now - cache["at"] < 600:
        return cache.get("v")
    out = {}
    try:
        for sym in ("^AXMJ", "^AXJO"):
            url = "https://query1.finance.yahoo.com/v8/finance/chart/" + sym.replace("^", "%5E") + "?range=5d&interval=1d"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            m = json.loads(urllib.request.urlopen(req, timeout=10).read())["chart"]["result"][0]["meta"]
            out[sym] = (m["regularMarketPrice"] / m["chartPreviousClose"] - 1) * 100
        v = dict(diff=round(out["^AXMJ"] - out["^AXJO"], 2), materials=round(out["^AXMJ"], 2), asx200=round(out["^AXJO"], 2),
                 at=now_ist().strftime("%H:%M"))
    except Exception:  # noqa: BLE001
        v = None
    cache.update(at=now, v=v)
    return v
BUSY = threading.Event()           # set while a cycle is fetching candles: the slower 15-minute scan waits


def now_ist():
    return datetime.now(IST)


def ema(c, n):
    out, k, e = [], 2 / (n + 1), None
    for v in c:
        e = v if e is None else v * k + e * (1 - k); out.append(e)
    return out


def rsi(c, n=14):
    out = [None] * len(c)
    if len(c) <= n:
        return out
    g = l_ = 0.0
    for i in range(1, n + 1):
        d = c[i] - c[i - 1]; g += max(d, 0); l_ += max(-d, 0)
    g /= n; l_ /= n; out[n] = 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]; g = (g * (n - 1) + max(d, 0)) / n; l_ = (l_ * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)
    return out


def bb_upper(c, n=20, k=2.0):
    out = [None] * len(c)
    for i in range(n - 1, len(c)):
        w = c[i - n + 1:i + 1]; m = sum(w) / n
        out[i] = m + k * (sum((x - m) ** 2 for x in w) / n) ** 0.5
    return out


def rnd(v, tick=0.05, up=False):
    import math
    n = v / tick
    return round((math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)) * tick, 2)



def _stop_base(t):
    """6 Dec 2026 (Amritpal: "yes go ahead with -0.5 ATR", opt_bt v18 stop test: +0.36% a trade vs +0.24%, 12 vs 9 up days of 24):
    the first stop sits 0.5 x ATR(14, 5-min) under the signal candle's low (still at least 3% under the entry)."""
    return float(t["sig_low"]) - CFG.get("stop_atr", 0.5) * float(t.get("sig_atr") or 0)

class OptTrader:
    def __init__(self, broker, data_dir, rows_fn, pcr_fn, log=lambda ev, **kw: print(ev, kw), alert=None):
        self.b, self.rows_fn, self.pcr_fn, self.log = broker, rows_fn, pcr_fn, log
        self.alert = alert or (lambda text, key=None: None)
        self.hist, self.hist_day, self.warm_day, self.cycle_secs = {}, None, None, None
        self.api_today, self.feed, self.fq_last, self.feed_ok, self.feed_err, self.feed_n = {}, {}, {}, 0.0, None, 0
        self.flock = threading.Lock()
        self.dir = data_dir
        self.sp = os.path.join(data_dir, "opt_trader.json"); self.mp = os.path.join(data_dir, "opt_trader_mode.json")
        self.hp = os.path.join(data_dir, "opt_trader_hist.jsonl")
        self.cp = os.path.join(data_dir, "opt_trader_cfg.json"); self._load_cfg()
        self.st = self._load()
        self.uni = None; self.uni_day = None; self.pcr = {}; self._stop_chk = 0.0
        self.lock = threading.Lock(); self.thread = None; self.last_cycle = None; self.last_error = None
        self.stage = "starting"; self.stage_at = None; self.fast = None; self.hlock = threading.Lock()

    # ------------------------------------------------------------------ user settings (25 Nov 2026, Amritpal: "lots and SL should be
    # user defined"): lots per trade, the daily stop (paper P&L, Rs) and how many trades may be open at once. Saved in
    # DATA/opt_trader_cfg.json; a change applies to NEW entries (open trades keep their size and stops).
    LIM = dict(lots=(1, 10), day_loss=(1000.0, 200000.0), max_open=(1, 10))

    def _load_cfg(self):
        try:
            c = json.load(open(self.cp))
            for k, (lo, hi) in self.LIM.items():
                if k in c:
                    CFG[k] = type(lo)(min(hi, max(lo, c[k])))
        except Exception:  # noqa: BLE001
            pass

    def set_cfg(self, **kw):
        c = {}
        for k, (lo, hi) in self.LIM.items():
            v = kw.get(k)
            if v is None:
                continue
            v = type(lo)(v)
            if not lo <= v <= hi:
                raise ValueError(f"{k} must be between {lo:g} and {hi:g}")
            c[k] = v
        old = {k: CFG[k] for k in self.LIM}
        CFG.update(c); json.dump({k: CFG[k] for k in self.LIM}, open(self.cp, "w"))
        self.log("opt_trader_cfg", old=old, new={k: CFG[k] for k in self.LIM})
        return {k: CFG[k] for k in self.LIM}

    # ------------------------------------------------------------------ state
    def _load(self):
        try:
            st = json.load(open(self.sp))
            if st.get("day") == str(now_ist().date()):
                return st
        except Exception:  # noqa: BLE001
            pass
        return dict(day=str(now_ist().date()), trades=[], stopped=False, notes=[])

    def _save(self):
        tmp = self.sp + ".tmp"; json.dump(self.st, open(tmp, "w")); os.replace(tmp, self.sp)

    def live(self):
        try:
            return bool(json.load(open(self.mp)).get("live"))
        except Exception:  # noqa: BLE001
            return False

    def set_live(self, on):
        json.dump(dict(live=bool(on), at=time.time()), open(self.mp, "w"))

    def _blk(self, why, key, hm):
        """count a signal candle by the rule that stopped it (or 'taken'); today's counts live in the state, past days in opt_blk.jsonl"""
        b = self.st.setdefault("blk", {}); r = b.setdefault(why, dict(n=0, ex=[])); r["n"] += 1
        r["ex"] = (r["ex"] + [f"{hm} {key}"])[-4:]

    def blk_week(self):
        out = []
        try:
            for line in open(os.path.join(os.path.dirname(self.hp), "opt_blk.jsonl")):
                try:
                    out.append(json.loads(line))
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
        if self.st.get("blk"):
            out.append(dict(day=self.st.get("day"), blk={k: v["n"] for k, v in self.st["blk"].items()}))
        return out[-10:]

    def note(self, txt):
        self.st.setdefault("notes", []).append(f"{now_ist():%d %b %H:%M} {txt}"); self.st["notes"] = self.st["notes"][-40:]
        self.log("opt_trader", note=txt)

    # ------------------------------------------------------------------ universe
    def universe(self):
        d = str(now_ist().date())
        if self.uni is not None and self.uni_day == d:
            return self.uni
        self._stage("building today's contract list")
        rows = self.rows_fn() or []
        # 3 Dec 2026 (Amritpal "Yes"): FINNIFTY and MIDCPNIFTY options passed 0% of the live liquidity checks (spread over 0.5%), so
        # their signals could never go to Angel - left out; NIFTY, BANKNIFTY and the 30 stocks stay.
        idx = [r for r in rows if r.get("kind") == "index" and r["symbol"] not in CFG["skip_idx"]]
        wide = self._wide_names()
        pool = [r for r in sorted([r for r in rows if r.get("kind") != "index"], key=lambda r: -(r.get("atm_vol5") or 0)) if r["symbol"] not in wide][:CFG["pool"]]
        stk = sorted(pool, key=lambda r: (-(r.get("move") or 0), -(r.get("atm_vol5") or 0)))[:CFG["top"]]
        if wide:
            self.note(f"left out for wide option spreads (median over {CFG['max_spread']:g}%, last 10 days): {', '.join(sorted(wide))}")
        if any(r.get("move") for r in pool):
            self.note("stocks picked by daily move (high beta) among the " + str(len(pool)) + " most-traded liquid options: "
                      + ", ".join(f"{r['symbol']} {r.get('move') or 0:.1f}%" for r in stk))
        uni = []
        for r in idx + stk:
            try:
                ex = date.fromisoformat(r["expiry"])
                k0 = self._pick_strike(r, ex)
                ce = self.b.opt_token(r["symbol"], ex, k0, "CE"); pe = self.b.opt_token(r["symbol"], ex, k0, "PE")
                if k0 != r["strike"] and ce and pe:
                    r = dict(r, strike=k0)
                elif not (ce and pe):
                    ce = self.b.opt_token(r["symbol"], ex, r["strike"], "CE"); pe = self.b.opt_token(r["symbol"], ex, r["strike"], "PE")
            except Exception:  # noqa: BLE001
                ce = pe = None
            if ce and pe:
                uni.append(dict(symbol=r["symbol"], kind=r.get("kind"), strike=r["strike"], expiry=r["expiry"], lot=r.get("lot") or 1,
                                ce=dict(token=ce[0], tsym=ce[1]), pe=dict(token=pe[0], tsym=pe[1])))
        try:
            self.pcr = {k: v.get("q") for k, v in ((self.pcr_fn() or {}).get("rows") or {}).items()}
        except Exception:  # noqa: BLE001
            self.pcr = {}
        self.uni, self.uni_day = uni, d
        self.note(f"contract list ready: {len(uni)} underlyings ({len(idx)} indices + {len(stk)} stocks), PCR for {len(self.pcr)}")
        return uni

    @staticmethod
    def _roundness(k):
        """how round a strike is: 1000s > 500s > 100s > 50s > 10s > 5s > 1s > the rest (higher = rounder)"""
        for n, u in enumerate((1000, 500, 100, 50, 10, 5, 1)):
            if abs(k / u - round(k / u)) < 1e-6:
                return 7 - n
        return 0

    def _pick_strike(self, r, ex):
        """1 Dec 2026: the ATM strike from the nightly list, its neighbours and the nearest round strike - the one with the most open
        interest (CE + PE, previous close) wins; ties go to the rounder strike. Falls back to the nightly strike on any problem."""
        k0 = float(r["strike"])
        try:
            S = [float(x) for x in (self.b.opt_strikes(r["symbol"], ex) or [])]
        except Exception:  # noqa: BLE001
            S = []
        if len(S) < 3 or k0 not in S:
            return r["strike"]
        i = S.index(k0); step = min(abs(S[i] - S[i - 1]) if i else 1e9, abs(S[i + 1] - S[i]) if i + 1 < len(S) else 1e9)
        cand = {S[j] for j in (i - 1, i, i + 1) if 0 <= j < len(S)}
        u = ROUND.get(r["symbol"])
        if u:
            kr = round(k0 / u) * u
            if kr in S and abs(kr - k0) <= u / 2 + 1e-6:
                cand.add(kr)
        else:                                                  # stocks: the roundest listed strike within one step
            near = [k for k in S if abs(k - k0) <= step + 1e-6]
            if near:
                cand.add(max(near, key=lambda k: (self._roundness(k), -abs(k - k0))))
        toks = {}
        for k in cand:
            for typ in ("CE", "PE"):
                try:
                    tk = self.b.opt_token(r["symbol"], ex, k, typ)
                except Exception:  # noqa: BLE001
                    tk = None
                if tk:
                    toks.setdefault(k, []).append(str(tk[0]))
        try:
            Q = self.b.fo_quotes("NFO", [t for v in toks.values() for t in v]) if toks else {}
        except Exception:  # noqa: BLE001
            Q = {}
        oi = {k: sum((Q.get(t) or {}).get("oi") or 0 for t in v) for k, v in toks.items() if len(v) == 2}
        if not oi or max(oi.values()) <= 0:
            return r["strike"]
        best = max(oi, key=lambda k: (oi[k], self._roundness(k), -abs(k - k0)))
        if best != k0:
            self.note(f"{r['symbol']} strike {best:g} instead of {k0:g} (open interest {oi[best]:,.0f} vs {oi.get(k0, 0):,.0f})")
        return int(best) if float(best).is_integer() else best

    # ------------------------------------------------------------------ liquidity (1 Dec 2026)
    def _liq(self, u, info, trig=None, sig_low=None):
        """None if the contract can take a live order now, else the reason (spread, depth, volume, premium, stop width)."""
        L = LIQ["index" if u.get("kind") == "index" else "stock"]
        q = self.fq_last.get(str(info["token"])) or {}
        if time.time() - self.feed_ok > 60 or not q:
            return "no fresh quote"
        bid, ask, ltp = q.get("bid") or 0, q.get("ask") or 0, q.get("ltp") or 0
        lot1 = u.get("lot") or 1
        if L["min_prem"] and ltp < L["min_prem"]:
            return f"premium {ltp:g} under Rs {L['min_prem']:g}"
        if bid <= 0 or ask <= 0 or ask < bid:
            return "no two-sided quote"
        mid = (bid + ask) / 2; sp = ask - bid
        if sp > max(L["spread"] * mid, CFG["tick"] + 1e-9 if u.get("kind") != "index" else 0):
            return f"spread {sp / mid * 100:.1f}%"
        if L.get("depth5_x"):
            need = L["depth5_x"] * CFG["lots"] * lot1
            b5, a5 = q.get("bq5", q.get("bq")) or 0, q.get("aq5", q.get("aq")) or 0
            if b5 < need or a5 < need:
                return f"thin book ({b5 / lot1:.0f} / {a5 / lot1:.0f} lots in the top 5 bid / ask levels, need {need / lot1:.0f})"
        elif (q.get("bq") or 0) < L["depth_lots"] * lot1 or (q.get("aq") or 0) < L["depth_lots"] * lot1:
            return f"thin book ({(q.get('bq') or 0) / lot1:.0f} / {(q.get('aq') or 0) / lot1:.0f} lots at the best bid / ask)"
        if (q.get("vol") or 0) < L["vol_lots"] * lot1:
            return f"only {(q.get('vol') or 0) / lot1:.0f} lots traded today"
        if trig and sig_low is not None and (trig - sig_low) / trig > L["stop_cap"]:
            return f"stop {(trig - sig_low) / trig * 100:.1f}% away (cap {L['stop_cap'] * 100:.0f}%)"
        return None

    def _liq_record(self):
        """every check: did each contract pass spread / depth now? Stored per day per underlying in opt_liq.json (last 30 days)."""
        p = os.path.join(self.dir, "opt_liq.json"); day = str(now_ist().date())
        try:
            D = json.load(open(p))
        except Exception:  # noqa: BLE001
            D = {}
        sp = os.path.join(self.dir, "opt_spread.json")
        try:
            S = json.load(open(sp))
        except Exception:  # noqa: BLE001
            S = {}
        wp = os.path.join(self.dir, "opt_liqwhy.json")
        try:
            W = json.load(open(wp))
        except Exception:  # noqa: BLE001
            W = {}
        for u in self.uni or []:
            for sd in ("ce", "pe"):
                why = self._liq(u, u[sd])
                if why == "no fresh quote":
                    continue
                d = D.setdefault(u["symbol"], {}).setdefault(day, [0, 0]); d[0] += why is None; d[1] += 1
                # 3 Dec 2026 (Amritpal: live on, yet no option order reached Angel): which rule blocks - counted per underlying per day
                c = W.setdefault(u["symbol"], {}).setdefault(day, {}); k = liq_cat(why); c[k] = c.get(k, 0) + 1
                q = self.fq_last.get(str(u[sd]["token"])) or {}; b, a = q.get("bid") or 0, q.get("ask") or 0
                if b > 0 and a >= b:                                   # 2 Dec 2026: keep the actual spread too (% of mid, premium)
                    S.setdefault(u["symbol"], {}).setdefault(day, []).append([sd, round((a - b) / ((a + b) / 2) * 100, 2), round((a + b) / 2, 2)])
        for k in list(S):
            S[k] = {d: v for d, v in sorted(S[k].items())[-10:]}
        try:
            tmp = sp + ".tmp"; json.dump(S, open(tmp, "w"), separators=(",", ":")); os.replace(tmp, sp)
        except Exception:  # noqa: BLE001
            pass
        for k in list(W):
            W[k] = {d: v for d, v in sorted(W[k].items())[-10:]}
        try:
            tmp = wp + ".tmp"; json.dump(W, open(tmp, "w"), separators=(",", ":")); os.replace(tmp, wp)
        except Exception:  # noqa: BLE001
            pass
        for k in list(D):
            D[k] = {d: v for d, v in sorted(D[k].items())[-30:]}
        try:
            tmp = p + ".tmp"; json.dump(D, open(tmp, "w")); os.replace(tmp, p)
        except Exception:  # noqa: BLE001
            pass

    def _wide_names(self):
        """underlyings whose options' median bid-ask spread over the last 10 days (3+ days seen) is above CFG max_spread %"""
        import statistics as _st
        try:
            S = json.load(open(os.path.join(self.dir, "opt_spread.json")))
        except Exception:  # noqa: BLE001
            return set()
        out = set()
        for k, v in S.items():
            if k in ROUND:
                continue
            days = sorted(v.items())[-10:]
            xs = [x[1] for _, dd in days for x in dd]
            if len(days) >= 3 and len(xs) >= 20 and _st.median(xs) > CFG["max_spread"]:
                out.add(k)
        return out

    def _illiquid_names(self):
        try:
            D = json.load(open(os.path.join(self.dir, "opt_liq.json")))
        except Exception:  # noqa: BLE001
            return set()
        out = set()
        for k, v in D.items():
            if k in ROUND:
                continue
            days = sorted(v.items())[-10:]
            if len(days) >= 3:
                ok, n = sum(x[0] for _, x in days), sum(x[1] for _, x in days)
                if n and ok / n < 0.40:
                    out.add(k)
        return out

    def _bid_px(self, t, step=0):
        """sell price: best bid minus `step` ticks (fresh quote); last price - 2% when no bid.
        19 Dec 2026 (audit): the floor of 95% of the first stop applies to the FIRST try of an ordinary exit only. After that (and for
        urgent exits: 15:15, Square off all, a gap through the stop) there is no floor - in a fast fall the old floor kept every sell
        at the stop's own limit, so nothing sold."""
        try:
            q = (self.b.fo_quotes("NFO", [t["token"]]) or {}).get(str(t["token"])) or {}
        except Exception:  # noqa: BLE001
            q = {}
        bid = q.get("bid") or 0; ask = q.get("ask") or 0
        if step == 0 and bid > 0 and ask >= bid and CFG.get("exit_mid_secs"):
            px = (bid + ask) / 2                                  # 16 Dec 2026: first try in the middle of the spread
            px = math.floor(px / CFG["tick"] + 1e-9) * CFG["tick"]
        elif bid <= 0:
            ltp = q.get("ltp") or self.b.ltp_ex("NFO", t["tsym"], t["token"]) or t.get("exit") or t["entry"]
            px = ltp * 0.98
        else:
            px = bid - max(0, step - (1 if CFG.get("exit_mid_secs") else 0)) * CFG["tick"]
        floor = (t.get("stop0") or t.get("stop") or 0) * 0.95 if step == 0 and not t.get("urgent") else 0
        return rnd(max(px, floor, CFG["tick"]))

    # ------------------------------------------------------------------ loop
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._loop, daemon=True); self.thread.start()
        self.fast = threading.Thread(target=self._fast_loop, daemon=True); self.fast.start()
        threading.Thread(target=self._feed_loop, daemon=True).start()
        t = now_ist()
        if t.weekday() < 5 and (9, 15) <= (t.hour, t.minute) < (15, 30):      # started in market hours (a restart): get ready now
            threading.Thread(target=self._warm_now, daemon=True).start()
        else:
            self._stage("waiting for the market (ready at 09:00, first check 09:20)")

    def _warm_now(self):
        try:
            self.prewarm()
        except Exception as ex:  # noqa: BLE001
            self.last_error = f"{now_ist():%d %b %H:%M} get ready: {str(ex)[:180]}"

    # ------------------------------------------------------------------ live quote feed (19 Nov 2026)
    # Candle-history calls (one per contract every 5 minutes) took 8-12 s each on Angel and half came back empty, so a check
    # took 9-12 minutes. Instead: poll Angel's quote API every 5 s for all contracts (50 per call) and build today's 5-minute
    # candles here. Earlier days are downloaded once a day; a contract falls back to a history call only if the feed is stale.
    def _feed_loop(self):
        while True:
            t = now_ist()
            if t.weekday() < 5 and (9, 15) <= (t.hour, t.minute) < (15, 31) and self.uni and self.uni_day == str(t.date()):
                try:
                    self._poll(); self.feed_ok = time.time(); self.feed_err = None
                except Exception as ex:  # noqa: BLE001
                    self.feed_err = f"{now_ist():%H:%M:%S} {str(ex)[:120]}"
                time.sleep(5)
            else:
                time.sleep(15)

    @staticmethod
    def _bucket(t):
        return (t - timedelta(minutes=t.minute % 5, seconds=t.second, microseconds=t.microsecond)).strftime("%Y-%m-%dT%H:%M")

    def _poll(self):
        toks = [u[sd]["token"] for u in (self.uni or []) for sd in ("ce", "pe")]
        Q = self.b.fo_quotes("NFO", toks); t = now_ist(); b = self._bucket(t); day = str(t.date())
        with self.flock:
            if getattr(self, "feed_day", None) != day:
                self.feed, self.fq_last, self.feed_day = {}, {}, day
            for tk, q in Q.items():
                p = q.get("ltp") or 0
                if p <= 0:
                    continue
                F = self.feed.setdefault(tk, {}); last = self.fq_last.get(tk); c = F.get(b)
                if c is None:
                    F[b] = c = dict(o=p, h=p, l=p, c=p, v0=(last or q)["vol"], v=q["vol"], late=(t.minute % 5) * 60 + t.second > 20)
                else:
                    c["h"], c["l"], c["c"], c["v"] = max(c["h"], p), min(c["l"], p), p, q["vol"]
                if last:                                     # a new day high / low between two polls belongs to this candle
                    if q["high"] > last["high"] > 0:
                        c["h"] = max(c["h"], q["high"])
                    if 0 < q["low"] < last["low"]:
                        c["l"] = min(c["l"], q["low"])
                self.fq_last[tk] = q
            self.feed_n = len(Q)
        if Q and not getattr(self, "feed_noted", None) == day:
            self.feed_noted = day; v = sum(1 for q in Q.values() if q.get("vol")); a = sum(1 for q in Q.values() if q.get("atp"))
            self.note(f"live quotes on: {len(Q)} contracts every 5 s · volume in {v}, average price in {a}")

    def _feed_bars(self, token):
        """completed 5-minute candles built from quotes, or None when the feed is not fresh (then the history call is used)."""
        if time.time() - self.feed_ok > 60:
            return None
        cut = self._bucket(now_ist() - timedelta(minutes=5))
        with self.flock:
            F = dict(self.feed.get(str(token), {}))
        return [(k, c["o"], c["h"], c["l"], c["c"], max(0.0, c["v"] - c["v0"]), c["late"]) for k, c in sorted(F.items()) if k <= cut]

    def _stage(self, txt):
        self.stage = txt; self.stage_at = now_ist().strftime("%H:%M:%S")

    def _fast_loop(self):
        """19 Nov 2026 (Amritpal: a 5-minute delay before the stop is a risk): while a live buy is waiting on Angel, look at the order
        book every 10 seconds and put the stop-loss on Angel as soon as the buy fills."""
        while True:
            time.sleep(10)
            t0 = now_ist()
            if t0.weekday() >= 5 or not ((9, 15) <= (t0.hour, t0.minute) <= (15, 31)):
                continue
            try:
                self.watch_mid_entries()
            except Exception as ex:  # noqa: BLE001
                self.log("opt_trader_mid", error=str(ex)[:160])
            try:
                self.watch_fills()
            except Exception as ex:  # noqa: BLE001
                self.log("opt_trader_fast", error=str(ex)[:160])
            try:
                self.watch_exits()
            except Exception as ex:  # noqa: BLE001
                self.log("opt_trader_exits", error=str(ex)[:160])

    def watch_mid_entries(self):
        """16 Dec 2026: wide-spread contracts - once the price trades at the trigger, a LIMIT buy at the middle of bid / ask, stepped
        toward the ask every mid_entry_secs (never above the trade's limit)."""
        due = [t for t in self.st.get("trades", []) if t.get("mid_entry") and t.get("live") and t["state"] in ("pending", "open")
               and t.get("live_entry") is None and not t.get("live_rejected")]
        if not due or time.time() - self.feed_ok > 30:
            return
        om = self.b.order_map() if any(t.get("oid") for t in due) else {}
        if not self.lock.acquire(timeout=8):
            return
        try:
            now = time.time()
            for t in due:
                if t["state"] not in ("pending", "open") or t.get("live_entry") is not None:
                    continue
                q = self.fq_last.get(str(t["token"])) or {}
                bid, ask, ltp = q.get("bid") or 0, q.get("ask") or 0, q.get("ltp") or 0
                if bid <= 0 or ask < bid:
                    continue
                mid = (bid + ask) / 2; cap = t["limit"]
                up = lambda v: math.ceil(v / CFG["tick"] - 1e-9) * CFG["tick"]  # noqa: E731
                if not t.get("oid"):
                    # 18 Dec 2026 (DIXON 29 Dec 13000 PE: bought 533.05 at 09:30 with the trigger at 545.05 - the old test "ask <= trigger"
                    # was true whenever the price sat UNDER the trigger, so wide-spread trades bought before the breakout). Now only a
                    # trade (ltp) or a bid at / above the trigger counts, or the paper trade already filled.
                    if not (ltp >= t["trigger"] or bid >= t["trigger"] or t["state"] == "open"):
                        continue                                  # not traded at the trigger yet
                    px = rnd(min(cap, up(mid)))
                    try:
                        t["oid"] = self.b.nfo_order(t["tsym"], t["token"], "BUY", t["lot"], px); t["mid_px"] = px
                        t["mid_tries"] = 0; t["mid_sent"] = now; t["live_state"] = f"limit buy at the mid {px} (bid {bid} / ask {ask})"
                        self.note(f"{t['key']} live buy at the middle of the spread: {px} (bid {bid}, ask {ask})")
                    except Exception as ex:  # noqa: BLE001
                        t["live_rejected"] = True; t["live_state"] = f"buy order rejected: {str(ex)[:120]}"
                        self.alert(f"{t['key']}: Angel rejected the live buy: {str(ex)[:100]}", key=f"otr:rej:{t['key']}:{t['signal']}")
                    continue
                st_ = str((om.get(t["oid"]) or {}).get("status", "")).lower()
                if st_ in ("complete", "rejected") or now - t.get("mid_sent", now) < CFG["mid_entry_secs"] or t.get("mid_tries", 0) >= CFG["mid_entry_tries"]:
                    continue
                n = t.get("mid_tries", 0) + 1
                px = rnd(min(cap, up(mid + (ask - mid) * min(1.0, n / 2))))     # half way to the ask, then the ask
                if px <= t.get("mid_px", 0):
                    t["mid_tries"] = n; t["mid_sent"] = now; continue
                try:
                    self.b.cancel_order(t["oid"], "NORMAL")
                    o2 = self.b.order_map().get(t["oid"]) or {}
                    if str(o2.get("status", "")).lower() == "complete":
                        continue                                  # it filled while we were cancelling: watch_fills books it
                    if int(o2.get("filled") or 0) > 0:            # 19 Dec 2026 (audit): part-filled - keep that part, protect it
                        t["lot"] = int(o2["filled"]); self._live_filled(t, o2)
                        self.note(f"{t['key']} live buy part-filled ({t['lot']}) - kept that part with its stop"); continue
                    t["oid"] = self.b.nfo_order(t["tsym"], t["token"], "BUY", t["lot"], px); t["mid_px"] = px
                    t["mid_tries"] = n; t["mid_sent"] = now; t["live_state"] = f"limit buy moved to {px} (bid {bid} / ask {ask})"
                except Exception as ex:  # noqa: BLE001
                    t["live_state"] = f"could not move the buy - check Angel: {str(ex)[:80]}"
            self._save()
        finally:
            self.lock.release()

    def _orphan_fill(self, t, o, qty):
        """19 Dec 2026 (audit): a live buy filled (fully or partly) after its trade was cancelled / closed - sell it straight away."""
        avg = float(o.get("avg") or t.get("trigger") or 0)
        t.update(live_entry=avg, lot=int(qty), urgent=True, live_state=f"buy filled after the trade ended ({qty} at {avg}) - selling it now")
        t.pop("cancel_pending", None)
        if t["state"] != "closed":
            t.update(state="closed", exit=t.get("exit") or avg, exit_at=t.get("exit_at") or now_ist().strftime("%Y-%m-%dT%H:%M"),
                     why=t.get("why") or "buy filled after the trade ended", pnl=t.get("pnl") or 0, closed_wall=time.time())
        t["hist_due"] = True
        self.alert(f"{t['key']}: the live buy filled after the trade ended ({qty} at {avg}) - selling it at the bid now", key=f"otr:orphan:{t['key']}:{t['signal']}")

    def watch_fills(self):
        want = [t for t in self.st.get("trades", []) if t.get("oid") and t.get("live_entry") is None and not t.get("live_rejected")
                and (t["state"] in ("pending", "open") or t.get("cancel_pending"))]
        if not want:
            return
        om = self.b.order_map()
        if not self.lock.acquire(timeout=8):
            return
        try:
            for t in self.st.get("trades", []):
                if t.get("cancel_pending") and t.get("oid") and t.get("live_entry") is None:
                    o = om.get(t["oid"]) or {}; s_ = str(o.get("status", "")).lower(); f_ = int(o.get("filled") or 0)
                    if s_ == "complete" or (s_ in ("cancelled", "rejected") and f_ > 0):
                        if t["state"] == "open":                    # the trade is still running: take the lot it got
                            t.pop("cancel_pending", None); t["lot"] = f_ or t["lot"]; self._live_filled(t, o)
                        else:
                            self._orphan_fill(t, o, f_ or t["lot"])
                    elif s_ in ("cancelled", "rejected"):
                        t.pop("cancel_pending", None)
                    elif o and time.time() - t.get("cxl_at", 0) >= 30:
                        t["cxl_at"] = time.time()
                        try:
                            self.b.cancel_order(t["oid"], "NORMAL" if t.get("mid_entry") else "STOPLOSS")
                        except Exception:  # noqa: BLE001
                            pass
                    continue
                if t.get("oid") and t.get("live_entry") is None and not t.get("live_rejected") and t["state"] in ("pending", "open"):
                    o = om.get(t["oid"]) or {}
                    if str(o.get("status", "")).lower() == "complete":
                        self._live_filled(t, o)
                    elif str(o.get("status", "")).lower() == "rejected":   # 23 Nov 2026: Angel took the order, then its risk check refused it (e.g. margin)
                        why = str(o.get("text") or "no reason given")[:140]; t["live_rejected"] = True
                        t["live_state"] = f"Angel rejected the buy: {why}"
                        self.alert(f"{t['key']}: Angel rejected the live buy: {why}", key=f"otr:rej2:{t['key']}:{t['signal']}")
                        self.note(f"{t['key']} live buy rejected by Angel: {why} (paper trade carries on)")
            self._save()
        finally:
            self.lock.release()

    def watch_exits(self):
        """1 Dec 2026: a closed paper trade whose live lot is still on Angel - re-price the sell every 60 s (1 tick lower each time)
        and alert if Angel still holds it 2 minutes after the paper exit; a 1R half-booking that has not filled is re-priced the same way."""
        due = [t for t in self.st.get("trades", []) if (t["state"] == "closed" and t.get("live_entry") is not None and t.get("live_exit") is None)
               or ((t.get("half") or {}).get("live_oid") and not (t.get("half") or {}).get("live_done"))]
        guard = [t for t in self.st.get("trades", []) if t["state"] == "open" and t.get("live_entry") is not None and t.get("live_exit") is None
                 and not t.get("live_gone")] if time.time() - self._stop_chk >= 20 else []
        if not due and not guard:
            return
        om = self.b.order_map()
        if not self.lock.acquire(timeout=8):
            return
        try:
            now = time.time()
            for t in due:
                h = t.get("half") or {}
                if h.get("live_oid") and not h.get("live_done"):
                    st_ = str((om.get(h["live_oid"]) or {}).get("status", "")).lower()
                    if st_ == "complete":
                        h["live_done"] = True; h["live_px"] = (om[h["live_oid"]].get("avg") or h.get("px"))
                    elif now - h.get("sent", now) >= 60 and st_ not in ("rejected",) and h.get("tries", 0) < 10:
                        try:
                            self.b.cancel_order(h["live_oid"], "NORMAL")
                            h["tries"] = h.get("tries", 0) + 1
                            h["live_oid"] = self.b.nfo_order(t["tsym"], t["token"], "SELL", h["qty"], self._bid_px(t, h["tries"])); h["sent"] = now
                        except Exception as ex:  # noqa: BLE001
                            self.alert(f"{t['key']}: the 1R half-booking did not fill and could not be re-priced - check Angel: {str(ex)[:80]}",
                                       key=f"otr:half2:{t['key']}:{t['signal']}")
                            h["live_done"] = True
                if t["state"] == "closed" and t.get("live_entry") is not None and t.get("live_exit") is None:
                    self._live_exit(t, om)
                    if not t.get("late_alert") and t.get("closed_wall") and now - t["closed_wall"] >= 120 and t.get("live_exit") is None:
                        t["late_alert"] = True
                        self.alert(f"{t['key']}: the paper trade closed at {t.get('exit')} but Angel still holds the live lot "
                                   f"({t.get('live_state') or 'sell not filled yet'}) - the app keeps re-pricing it every minute; check Angel",
                                   key=f"otr:late:{t['key']}:{t['signal']}")
            if guard:
                self._stop_chk = now
                for t in guard:
                    if self._gap_through(t, now):
                        continue
                    if now_ist().strftime("%H:%M:%S") >= CFG["eod"] + ":40":   # 19 Dec 2026: the 15:15 check is late or failed - close it here
                        ltp = (self.fq_last.get(str(t["token"])) or {}).get("ltp") or t.get("now") or t["entry"]
                        t["urgent"] = True; self._close(t, ltp, now_ist().strftime("%Y-%m-%dT%H:%M"), "15:15 square-off"); continue
                    if t.get("old_stop_oid"):                     # 19 Dec 2026: half booked, old full-size stop still to cancel
                        os_ = str((om.get(t["old_stop_oid"]) or {}).get("status", "")).lower()
                        if os_ in ("cancelled", "rejected", "complete"):
                            if os_ != "complete":
                                self._place_rest_stop(t)
                            else:
                                t.pop("old_stop_oid", None)
                                self.alert(f"{t['key']}: the old full-size stop filled after the half booking - Angel may now be SHORT; check it",
                                           key=f"otr:oldfill:{t['key']}:{t['signal']}")
                        else:
                            try:
                                self.b.cancel_order(t["old_stop_oid"], "STOPLOSS"); self._place_rest_stop(t)
                            except Exception:  # noqa: BLE001
                                pass
                        continue
                    self._check_stop(t, om, now)
            self._save()
        finally:
            self.lock.release()

    def _gap_through(self, t, now):
        """19 Dec 2026 (audit): the Angel stop is a stop-limit with its limit 5% under the trigger. If the price falls below that
        limit, the stop triggers but cannot fill. When the live price has stayed under the limit for 30 s, close the paper trade at
        that price; the live sell then goes in at the bid (no floor) on the next pass. -> True when it closed the trade."""
        ls = t.get("live_stop")
        if not ls or t.get("live_exit") is not None:
            return False
        ltp = (self.fq_last.get(str(t["token"])) or {}).get("ltp") or 0
        if not ltp or ltp >= rnd(ls * 0.95):
            t.pop("gap_since", None); return False
        if now - t.setdefault("gap_since", now) < 30:
            return False
        t["urgent"] = True
        self._close(t, ltp, now_ist().strftime("%Y-%m-%dT%H:%M"), "stop (price fell below the stop order's limit)")
        self.alert(f"{t['key']}: price {ltp} fell below the stop order's limit {rnd(ls * 0.95)} - selling at the bid now",
                   key=f"otr:gap:{t['key']}:{t['signal']}")
        return True

    STOP_OK = ("open", "trigger pending", "open pending", "validation pending", "modify pending", "modified", "put order req received",
               "after market order req received", "")

    def _check_stop(self, t, om, now):
        """1 Dec 2026 (Amritpal, SWIGGY 180 CE: after the 1R booking the second lot had NO stop on Angel - the new stop was taken and then
        rejected, or never placed, and nothing checked): every 20 s while a live lot is held, the stop order must be working on Angel.
        Missing / rejected / cancelled (not by the app) -> read Angel's reason, place it again (twice at most) and alert; a lot already
        closed by hand gets nothing. A stop that filled is left to the normal exit path."""
        so = t.get("live_stop_oid")
        o = (om or {}).get(str(so)) if so else None
        st = str((o or {}).get("status", "")).lower()
        if so and o is None:                                  # a fresh order can take a moment to show in the order book
            if now - t.setdefault("stop_missing_since", now) < 60:
                return
        elif so and (st in self.STOP_OK or st == "complete"):
            t.pop("stop_missing_since", None); return
        why = (f"Angel {st}: {str(o.get('text') or 'no reason given')[:100]}" if o else "not in Angel's order book") if so else "never placed"
        try:
            held = sum(int(p.get("netqty") or 0) for p in (self.b.fo_positions() or []) if str(p.get("tsym")) == str(t["tsym"]))
        except Exception as ex:  # noqa: BLE001
            self.alert(f"{t['key']}: the stop on Angel looks missing ({why}) and the position book could not be read - check Angel now: {str(ex)[:60]}",
                       key=f"otr:stopchk:{t['key']}:{t['signal']}"); return
        if held <= 0:
            t["live_gone"] = True; t["live_state"] = "closed in Angel by hand"
            self.note(f"{t['key']} no longer held on Angel (closed by hand) - no stop needed"); return
        n = t.get("stop_fix", 0)
        if n >= 2:
            if not t.get("stop_fix_gave_up"):
                t["stop_fix_gave_up"] = True; t["live_state"] = "NO STOP on Angel"
                self.alert(f"{t['key']}: still NO stop on Angel after 2 tries ({why}) - put a stop at {t['stop']} for {held} in Angel now, or sell it",
                           key=f"otr:stopgive:{t['key']}:{t['signal']}")
            return
        t["stop_fix"] = n + 1; t.pop("stop_missing_since", None)
        qty = min(int(t["lot"]), held)
        try:
            t["live_stop_oid"] = self.b.nfo_order(t["tsym"], t["token"], "SELL", qty, rnd(t["stop"] * 0.95), trigger=t["stop"])
            t["live_stop"] = t["stop"]; t["live_state"] = "stop placed again on Angel"
            self.alert(f"{t['key']}: the stop on Angel was missing ({why}) - placed it again: {qty} at {t['stop']}", key=f"otr:restop2:{t['key']}:{t['signal']}:{n}")
            self.note(f"{t['key']} stop on Angel missing ({why}) - placed again {qty} at {t['stop']}")
        except Exception as ex:  # noqa: BLE001
            t["live_stop_oid"] = None; t["live_state"] = "NO STOP on Angel"
            self.alert(f"{t['key']}: the stop on Angel is missing ({why}) and Angel refused a new one ({str(ex)[:80]}) - put a stop at {t['stop']} in Angel now, or sell it",
                       key=f"otr:restopfail:{t['key']}:{t['signal']}:{n}")

    def _live_filled(self, t, o):
        """Angel filled the live buy: record it and place the stop-limit sell right away (trigger = the trade's stop, limit 5% below)."""
        e = float(o.get("avg") or t.get("entry") or t["trigger"])
        # 17 Dec 2026: same first stop as the paper trade (0.5 ATR under the signal low, at least 3% under the entry). Until now this
        # used the signal low itself, so the Angel stop sat tighter than the paper one (DIXON 17 Dec: Angel 295.25 vs paper 287.8 -
        # stopped live at 293 while the paper trade ran to 1R and beyond).
        stop = t.get("stop") or rnd(e - max(e - _stop_base(t), e * 0.03))
        t["live_entry"] = e; t["live_state"] = "bought on Angel"; t["live_fill_at"] = now_ist().strftime("%d %b %H:%M:%S")
        try:
            t["live_stop_oid"] = self.b.nfo_order(t["tsym"], t["token"], "SELL", t["lot"], rnd(stop * 0.95), trigger=stop)
            t["live_stop"] = stop; t["live_state"] = "bought · stop on Angel"
            self.note(f"{t['key']} bought on Angel {e} · stop {stop} placed")
        except Exception as ex:  # noqa: BLE001
            t["live_state"] = f"bought · STOP NOT PLACED - put it in Angel: {str(ex)[:100]}"
            self.alert(f"{t['key']}: bought on Angel at {e} but the STOP was NOT placed - put a stop at {stop} in Angel now", key=f"otr:nostop:{t['key']}:{t['signal']}")
            self.note(f"{t['key']} bought on Angel {e} · STOP NOT PLACED: {str(ex)[:80]}")

    def _loop(self):
        while True:
            t = now_ist()
            if t.weekday() < 5 and (9, 0) <= (t.hour, t.minute) < (9, 15) and self.warm_day != str(t.date()):
                try:
                    self.prewarm()
                except Exception as ex:  # noqa: BLE001
                    self.last_error = f"{now_ist():%d %b %H:%M} prewarm: {str(ex)[:180]}"
                    self.alert(f"Option trader could not get ready before the open: {str(ex)[:120]}", key=f"otr:warm:{t.date()}")
                    time.sleep(60)
                continue
            if t.weekday() < 5 and (9, 20) <= (t.hour, t.minute) < (15, 30):
                # run 8 s after each 5-minute candle closes; the last check is 15:30:08 (9 Dec 2026: a 15:35 check after the close
                # had no live quotes, fell back to a history call for every contract and took ~165 s)
                nxt = (t.replace(second=0, microsecond=0) + timedelta(minutes=5 - t.minute % 5)) + timedelta(seconds=8)
                time.sleep(max(1, (nxt - now_ist()).total_seconds()))
                try:
                    self.cycle()
                except Exception as ex:  # noqa: BLE001
                    self.last_error = f"{now_ist():%d %b %H:%M} {str(ex)[:200]}"; self.log("opt_trader_error", error=str(ex)[:200])
            else:
                time.sleep(60)

    def prewarm(self):
        """19 Nov 2026: before 09:15 build the contract list and load the earlier days' 5-minute candles of every contract once, so each
        5-minute check only downloads today's candles (one light call per contract instead of six days)."""
        t0 = time.time(); self._stage("getting ready before the open")
        uni = self.universe(); n = 0
        self._stage(f"loading earlier days' candles for {2 * len(uni)} contracts (once a day); live quotes already on")
        for u in uni:
            for side in ("ce", "pe"):
                try:
                    self._load_hist(u[side]["token"]); n += 1
                except Exception as ex:  # noqa: BLE001
                    self.log("opt_trader_fetch", symbol=u["symbol"], error=str(ex)[:120])
        self.warm_day = str(now_ist().date())
        self._stage(f"ready: {n} contracts loaded in {time.time() - t0:.0f} s, checks every 5 minutes")
        self.note(f"ready before the open: {len(uni)} underlyings, {n} contracts, {time.time() - t0:.0f} s")
        self.alert(f"Option trader ready: {len(uni)} underlyings, {n} contracts{' · LIVE orders ON' if self.live() else ' · paper only'}",
                   key=f"otr:ready:{now_ist().date()}")

    @staticmethod
    def _norm(B, upto=None):
        out = []
        for x in B:
            try:
                ts = datetime.fromisoformat(str(x[0]))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=IST)
            except Exception:  # noqa: BLE001
                continue
            if upto is None or ts <= upto:
                out.append((ts.astimezone(IST).strftime("%Y-%m-%dT%H:%M"), x[1], x[2], x[3], x[4], x[5]))
        return out

    def _load_hist(self, token):
        with self.hlock:                                     # the start-up warm-up and a check never download the same contract twice
            self._load_hist1(token)

    def _load_hist1(self, token):
        day = str(now_ist().date())
        if self.hist_day != day:
            self.hist, self.api_today, self.hist_day = {}, {}, day
        if token not in self.hist:
            fails = getattr(self, "hist_fail", {})
            if time.time() - fails.get(token, 0) < 600:          # Angel refused it recently: skip this contract, retry in 10 minutes
                raise RuntimeError("history not available yet (retry in 10 minutes)")
            try:
                B = self._norm(self.b.candles_int("NFO", token, "FIVE_MINUTE", 6), now_ist() - timedelta(minutes=5))
            except Exception:
                self.hist_fail = fails; fails[token] = time.time(); raise
            self.hist[token] = [x for x in B if x[0][:10] < day]; self.api_today[token] = [x for x in B if x[0][:10] == day]

    def _held(self, token):
        return any(str(t.get("token")) == str(token) and t.get("state") in ("pending", "open") for t in self.st.get("trades", []))

    def _bg_hist(self, token):
        q = self.__dict__.setdefault("_bgq", [])
        if token not in q:
            q.append(token)
        th = getattr(self, "_bgt", None)
        if th is None or not th.is_alive():
            self._bgt = threading.Thread(target=self._bg_run, daemon=True); self._bgt.start()

    def _bg_run(self):
        q = self._bgq
        while q:
            tk = q[0]
            try:
                self._load_hist(tk)
            except Exception as ex:  # noqa: BLE001
                self.log("opt_trader_fetch_bg", token=str(tk), error=str(ex)[:120])
            q.pop(0)

    def _bars(self, token):
        """earlier days (once a day) + today's candles: built from the quote feed; Angel's own candles for the part of today before
        the feed started (e.g. after a restart); a history call only when the feed is not running."""
        cut = now_ist() - timedelta(minutes=5)
        if not (self.hist_day == str(now_ist().date()) and token in self.hist) and not self._held(token):
            # 9 Dec 2026: a contract whose earlier days are missing (Angel refused them at 09:00, or a restart in market hours) used
            # to download them inside the check, 8-12 s each, so checks took 150-170 s. Now they load in the background and that
            # contract is skipped for this check only. A contract with an open trade still loads here, so its exit is never skipped.
            self._bg_hist(token)
            raise RuntimeError("earlier days loading in the background")
        self._load_hist(token)
        F = self._feed_bars(token)
        if F is None:
            today = self._norm(self.b.candles_int("NFO", token, "FIVE_MINUTE", 0), cut)
        else:
            api = {x[0]: x for x in self.api_today.get(token, [])}
            today = list(api.values()) + [x[:6] for x in F if x[0] not in api and not (x[6] and api)]
            today.sort(key=lambda x: x[0])
        return self.hist[token] + today

    def cycle(self):
        t0 = time.time()
        try:
            self._cycle()
        except Exception as ex:
            self.alert(f"Option trader check failed: {str(ex)[:140]}", key=f"otr:err:{now_ist():%Y-%m-%d %H}")
            raise
        finally:
            self.cycle_secs = round(time.time() - t0)
        if self.cycle_secs > 150:
            self.alert(f"Option trader is slow: the {now_ist():%H:%M} check took {self.cycle_secs} s (should be under 90 s). "
                       f"Signals are acted on late; consider Paper only.", key=f"otr:slow:{now_ist():%Y-%m-%d %H}")

    def _cycle(self):
        # 19 Nov 2026: candles are fetched OUTSIDE the lock (it takes tens of seconds) so the 10-second fill watcher can place stops meanwhile
        BUSY.set(); self._t_fetch = time.time()
        try:
            uni = self.universe(); day = str(now_ist().date())
            bars = {}; N = 2 * len(uni); k = 0
            for u in uni:
                for side in ("ce", "pe"):
                    k += 1; self._stage(f"reading 5-minute candles {k}/{N}")
                    try:
                        bars[(u["symbol"], side)] = self._bars(u[side]["token"])
                    except Exception as ex:  # noqa: BLE001
                        self.log("opt_trader_fetch", symbol=u["symbol"], error=str(ex)[:120])
        finally:
            BUSY.clear()
        self._stage("checking signals")
        with self.lock:
            if self.st.get("day") != str(now_ist().date()):
                for t in self.st.get("trades", []):
                    if t.get("hist_due"):
                        self._hist(t)
                if self.st.get("blk"):                              # keep yesterday's blocked-signal counts
                    try:
                        with open(os.path.join(os.path.dirname(self.hp), "opt_blk.jsonl"), "a") as f:
                            f.write(json.dumps(dict(day=self.st.get("day"), blk={k: v["n"] for k, v in self.st["blk"].items()})) + "\n")
                    except Exception:  # noqa: BLE001
                        pass
                self.st = dict(day=str(now_ist().date()), trades=[], stopped=False, notes=[])
            idx = {}
            for nm in ("NIFTY", "BANKNIFTY"):
                u = next((x for x in uni if x["symbol"] == nm), None)
                C, P = bars.get((nm, "ce")), bars.get((nm, "pe"))
                if u and C and P:
                    pm = {x[0]: x[4] for x in P}; prev = [x for x in C if x[0][:10] < day and x[0] in pm]
                    if prev:
                        ref = u["strike"] + prev[-1][4] - pm[prev[-1][0]]
                        idx[nm] = {x[0]: (u["strike"] + x[4] - pm[x[0]]) / ref * 100 - 100 for x in C if x[0][:10] == day and x[0] in pm and ref > 0}
            om = None
            if any(t.get("oid") or t.get("live_stop_oid") or t.get("live_exit_oid") for t in self.st["trades"]):
                try:
                    om = self.b.order_map()
                except Exception as ex:  # noqa: BLE001
                    self.note(f"order book unavailable: {ex}")
            self._cid = time.time()
            for u in uni:
                for side, other in (("ce", "pe"), ("pe", "ce")):
                    A, B = bars.get((u["symbol"], side)), bars.get((u["symbol"], other))
                    if A and B:
                        self._contract(u, side, A, B, idx, day, om)
            self._manage_orphans(day, om)
            # 19 Nov 2026: the live sell of a closed paper trade is checked / re-priced every cycle until Angel fills it
            for t in self.st["trades"]:
                if t["state"] == "closed" and t.get("live_entry") is not None and t.get("live_exit") is None:
                    self._live_exit(t, om)
            try:
                self._liq_record()
            except Exception as ex:  # noqa: BLE001
                self.log("opt_trader_liq", error=str(ex)[:120])
            first = self.last_cycle is None
            self.last_cycle = now_ist().strftime("%H:%M:%S")
            _n = now_ist(); _m = (_n.minute // 5 + 1) * 5
            _nx = (_n.replace(minute=0, second=8, microsecond=0) + timedelta(minutes=_m)).strftime("%H:%M:%S")
            self._stage(f"check done at {self.last_cycle} in {time.time() - getattr(self, '_t_fetch', time.time()):.0f} s, next at {_nx}")
            if first:
                self.note(f"first check done: {sum(1 for v in bars.values() if v)} of {2 * len(uni)} contracts had candles")
            self._save()

    def _manage_orphans(self, day, om):
        """19 Dec 2026 (audit): open / pending trades the contract loop did not reach (strike re-picked after a restart, the stock left
        today's list, or the other side's candles were missing) are managed with their own contract's candles."""
        for t in self.st["trades"]:
            if t["state"] not in ("pending", "open") or t.get("_mc") == self._cid:
                continue
            try:
                A = self._bars(t["token"])
            except Exception as ex:  # noqa: BLE001
                self.note(f"{t['key']}: could not read its candles ({str(ex)[:60]}) - the stop on Angel stays"); continue
            today = [i for i in range(len(A)) if A[i][0][:10] == day]
            if not today:
                continue
            c = [x[4] for x in A]; e5 = ema(c, 5)
            tr_ = [max(x[2] - x[3], abs(x[2] - A[q - 1][4]), abs(x[3] - A[q - 1][4])) if q else x[2] - x[3] for q, x in enumerate(A)]
            atr = [sum(tr_[max(0, q - 13):q + 1]) / len(tr_[max(0, q - 13):q + 1]) for q in range(len(tr_))]
            self._manage(t, A, e5, today[-1], None, t["lot"], om, atr); t["_mc"] = self._cid

    # ------------------------------------------------------------------ one contract
    def _open_count(self):
        return sum(1 for t in self.st["trades"] if t["state"] in ("pending", "open") and not t.get("skip_live"))

    def day_pnl(self):
        return sum(t.get("pnl") or 0 for t in self.st["trades"] if t["state"] == "closed" and not t.get("skip_live")) + \
            sum(t.get("upnl") or 0 for t in self.st["trades"] if t["state"] == "open" and not t.get("skip_live"))

    def _contract(self, u, side, A, B, idx, day, om):
        key = f"{u['symbol']}|{side.upper()}"; c = [x[4] for x in A]; n = len(A)
        today = [i for i in range(n) if A[i][0][:10] == day]
        if not today:
            return
        last = today[-1]; info = u[side]; lot = u["lot"] * CFG["lots"]
        e5 = ema(c, 5)
        tr_ = [max(x[2] - x[3], abs(x[2] - A[q - 1][4]), abs(x[3] - A[q - 1][4])) if q else x[2] - x[3] for q, x in enumerate(A)]
        atr = [sum(tr_[max(0, q - 13):q + 1]) / len(tr_[max(0, q - 13):q + 1]) for q in range(len(tr_))]     # ATR(14) as in opt_bt
        # 19 Dec 2026 (audit): a trade is managed only with ITS OWN contract's candles - after a restart the strike can be re-picked;
        # a trade on another strike (or a stock no longer in the list) is managed by _manage_orphans with its own token
        mine = [t for t in self.st["trades"] if t["key"] == key and t["state"] in ("pending", "open") and str(t.get("token")) == str(info["token"])]
        for t in mine:
            self._manage(t, A, e5, last, info, lot, om, atr); t["_mc"] = self._cid
        if mine or self.st.get("stopped"):
            return
        # signal on the newest completed candle only (a cycle sees each candle once)
        i = last; hm = A[i][0][11:16]
        if self.st.get("seen", {}).get(key) == A[i][0]:
            return
        self.st.setdefault("seen", {})[key] = A[i][0]
        if i < 1:
            return
        rs = rsi(c); bu = bb_upper(c)
        if rs[i] is None or rs[i - 1] is None or not (rs[i] > 60 >= rs[i - 1]) or bu[i] is None or c[i] <= bu[i]:
            return
        # 15 Dec 2026 (Amritpal: "There hasn't been much trades since long now" -> "Add"): from here every RSI-60 + upper-band candle
        # is counted by the first rule that stops it (or "taken"), per day, so a week shows which rule costs the most trades. Counting only.
        if hm >= CFG["last_entry"] or CFG["lull"][0] <= hm < CFG["lull"][1]:
            self._blk("lunch window (11:00-14:30) or after 15:00", key, hm); return
        pv = vv = 0.0
        for k in today:
            x = A[k]; pv += (x[2] + x[3] + x[4]) / 3 * x[5]; vv += x[5]
        va = pv / vv if vv else ((self.fq_last.get(str(info["token"])) or {}).get("atp") or c[i])
        bm = [x for x in B if x[0][:10] == day]; pv = vv = 0.0; ob = None
        for x in bm:
            pv += (x[2] + x[3] + x[4]) / 3 * x[5]; vv += x[5]
            if x[0] == A[i][0]:
                ob = (x[4], pv / vv if vv else ((self.fq_last.get(str(u["pe" if side == "ce" else "ce"]["token"])) or {}).get("atp") or x[4]))
        if not ob or not (c[i] > va and ob[0] < ob[1]):
            self._blk("VWAP check (option under its VWAP or the other side above)", key, hm); return
        nf, bn = (idx.get("NIFTY") or {}).get(A[i][0]), (idx.get("BANKNIFTY") or {}).get(A[i][0])
        if nf is None or bn is None or not ((side == "ce" and nf > 0 and bn > 0) or (side == "pe" and nf < 0 and bn < 0)):
            self._blk("Nifty and Bank Nifty not both with the trade", key, hm); return
        q = self.pcr.get(u["symbol"])
        if q is None:
            self._blk("no put-call ratio for this underlying", key, hm); return
        if not ((side == "ce" and q >= 4) or (side == "pe" and q <= 2)):
            self._blk("put-call ratio out of band", key, hm); return
        if u["symbol"] in METALS and CFG.get("asx_metal"):
            ax = asx_clue()
            if ax and ((side == "ce" and ax["diff"] < -CFG["asx_metal"] * 100) or (side == "pe" and ax["diff"] > CFG["asx_metal"] * 100)):
                self._blk("ASX metals clue", key, hm)
                self.note(f"{key} signal {hm} skipped: ASX materials {ax['diff']:+.2f}% vs ASX 200 says no {side.upper()} on metals today"); return
        if self._open_count() >= CFG["max_open"]:
            self._blk(f"{CFG['max_open']} trades already open", key, hm)
            self.note(f"{key} signal {hm} skipped: {CFG['max_open']} already open"); return
        if self.day_pnl() <= -CFG["day_loss"]:
            self._blk("daily loss limit", key, hm)
            self.st["stopped"] = True; self.note("daily loss limit reached: no new entries today"); return
        self._blk("taken", key, hm)
        trig = rnd(A[i][2] + CFG["tick"], up=True); lim = rnd(trig * (1 + CFG["limit_pct"]), up=True)
        t = dict(key=key, symbol=u["symbol"], side=side.upper(), tsym=info["tsym"], token=info["token"], lot=lot, lot1=u["lot"], lots_n=CFG["lots"], signal=A[i][0],
                 sig_low=A[i][3], sig_atr=round(atr[i], 2), trigger=trig, limit=lim, state="pending", bars_waited=0, pcr_q=q, nf=round(nf, 2), bn=round(bn, 2),
                 live=self.live())
        why = self._liq(u, info, trig, A[i][3]) if t["live"] else None
        if why and not CFG.get("liq_gate"):
            t["liq_note"] = why; why = None
        if why:
            t["live"] = False; t["skip_live"] = why; t["live_state"] = f"not sent: {why}"
        q0 = self.fq_last.get(str(info["token"])) or {}; b0, a0 = q0.get("bid") or 0, q0.get("ask") or 0
        sp0 = (a0 - b0) / ((a0 + b0) / 2) * 100 if b0 > 0 and a0 >= b0 else None
        if t["live"] and CFG.get("mid_entry_spread") and (sp0 is None or sp0 > CFG["mid_entry_spread"]):
            t["mid_entry"] = True; t["entry_spread"] = round(sp0, 2) if sp0 is not None else None
            t["live_state"] = (f"spread {sp0:.1f}%: " if sp0 is not None else "no two-sided quote: ") + f"buys at the middle of bid / ask once it trades at {trig}"
        elif t["live"]:
            try:
                t["oid"] = self.b.nfo_order(info["tsym"], info["token"], "BUY", lot, lim, trigger=trig)
                t["live_state"] = "buy order on Angel"
            except Exception as ex:  # noqa: BLE001
                t["live_state"] = f"buy order rejected: {str(ex)[:120]}"
                self.alert(f"{key}: Angel rejected the live buy: {str(ex)[:100]}", key=f"otr:rej:{key}:{A[i][0]}")
        self.st["trades"].append(t)
        self.note(f"{key} signal {hm}: buy above {trig}{' (LIVE order sent)' if t.get('oid') else ''}{f' - live skipped: {why} (paper record only)' if why else ''}")

    def _manage(self, t, A, e5, last, info, lot, om, atr=None):
        idx_of = {x[0]: k for k, x in enumerate(A)}
        s = idx_of.get(t["signal"])
        if s is None:
            return
        live_o = (om or {}).get(t.get("oid")) if t.get("oid") else None
        if t["state"] == "pending" and live_o and str(live_o.get("status", "")).lower() == "complete":
            e = float(live_o.get("avg") or t["trigger"]); risk = max(e - _stop_base(t), e * 0.03)      # Angel filled first: follow it
            t.update(state="open", entry=round(e, 2), stop=rnd(e - risk), stop0=rnd(e - risk), filled_at=A[last][0], fill_bar=last)
            self.note(f"{t['key']} bought on Angel {e}, stop {t['stop']}")
        if t["state"] == "pending":
            for k in range(s + 1 + t.get("checked", 0), last + 1):
                t["checked"] = k - s
                x = A[k]
                if x[3] < t["sig_low"]:
                    self._cancel(t, "signal low broke before the trigger"); return
                if x[2] > t["trigger"]:
                    e = max(t["trigger"], x[1])
                    if e > t["limit"]:
                        if x[3] <= t["limit"]:
                            e = t["limit"]
                        else:
                            continue
                    risk = max(e - _stop_base(t), e * 0.03)
                    t.update(state="open", entry=round(e, 2), stop=rnd(e - risk), stop0=rnd(e - risk), filled_at=x[0], fill_bar=k)
                    self.note(f"{t['key']} bought (paper) {t['entry']} at {x[0][11:16]}, stop {t['stop']}")
                    break
                if k - s >= CFG["trig_bars"]:
                    self._cancel(t, "not triggered in 3 candles"); return
            if t["state"] == "pending":
                return
        if t["state"] == "open":
            if live_o and t.get("live_entry") is None and str(live_o.get("status", "")).lower() == "complete":
                self._live_filled(t, live_o)
            # 19 Dec 2026 (audit): positions are found by candle TIME (fill time, last candle walked) - after a restart the reloaded
            # candle list can be shorter or longer, and stored list positions then pointed at the wrong candles
            fb = idx_of.get(t.get("filled_at"), t.get("fill_bar", s))
            if t.get("hi") is None:
                t["hi"] = A[fb][2] if fb < len(A) else t["entry"]; t.setdefault("stop0", t["stop"])
            wk = idx_of.get(t["walked_t"]) if t.get("walked_t") else t.get("walked", 0)
            for k in range(max(fb, wk if wk is not None else fb) + 1, last + 1):
                t["walked"] = k; t["walked_t"] = A[k][0]; x = A[k]
                if CFG.get("exit") == "atr2" and atr and k >= 1:
                    ns = rnd(t["hi"] - 2 * atr[k - 1])                 # 2 x ATR under the highest high so far, never lowered
                    if ns > t["stop"]:
                        t["stop"] = ns
                if x[3] <= t["stop"]:
                    why = ("2 ATR trail stop" if CFG.get("exit") == "atr2" else "breakeven stop") if t["stop"] > t.get("stop0", t["stop"]) else "stop"
                    self._close(t, min(t["stop"], x[1]), x[0], why); break
                if CFG.get("exit") == "ema5_half1" and not t.get("half") and (t.get("lots_n") or 1) >= 2:
                    tg = rnd(t["entry"] + (t["entry"] - t.get("stop0", t["stop"])))
                    if x[2] >= tg:
                        self._book_half(t, max(tg, x[1]), x[0])
                if CFG.get("exit") != "atr2" and x[4] < e5[k]:
                    self._close(t, x[4], x[0], "close below 5 EMA"); break
                t["hi"] = max(t["hi"], x[2])
                # 19 Dec 2026 (Amritpal: "Move to 15:15"): square off when the candle that ENDS at 15:15 closes (the 15:10 candle; the check
                # runs at 15:15:08). Before, it waited for the candle that starts at 15:15, so the sell went out at about 15:20.
                if (datetime.fromisoformat(x[0]) + timedelta(minutes=5)).strftime("%H:%M") >= CFG["eod"]:
                    t["urgent"] = True; self._close(t, x[4], x[0], "15:15 square-off"); break
            if t["state"] == "open":
                t["now"] = A[last][4]; t["upnl"] = round((A[last][4] - t["entry"] - 0.01 * t["entry"]) * t["lot"]) + int((t.get("half") or {}).get("pnl") or 0)
                self._live_restop(t, A[last][4])
            # a live stop that filled on Angel closes the live side even if the candles have not shown it yet
            if live_o is not None and t.get("live_stop_oid") and om and str((om.get(t["live_stop_oid"]) or {}).get("status", "")).lower() == "complete":
                t["live_exit"] = (om[t["live_stop_oid"]].get("avg") or t["stop"]); t["live_state"] = "stopped on Angel"

    def _book_half(self, t, px, at):
        """27 Nov 2026: 1R reached - book half the lots (paper at the 1R price), the rest's stop moves to the entry. Live: SELL the half
        first (limit 2% under the last price), then replace the Angel stop with one for the remaining lots at the entry. A refused sell
        keeps the full stop and alerts; nothing more is sold."""
        n = int(t.get("lots_n") or 1); ls = int(t.get("lot1") or (t["lot"] // max(1, n))); qh = (n // 2) * ls
        if qh <= 0 or qh >= t["lot"]:
            return
        pnl = round((px - t["entry"] - 0.01 * t["entry"]) * qh)
        t["half"] = dict(qty=qh, px=round(px, 2), at=at, pnl=pnl); t["lot"] -= qh
        t["stop"] = max(t["stop"], t["entry"])
        self.note(f"{t['key']} 1R reached: booked {qh} at {round(px, 2)} (paper {'+' if pnl >= 0 else '-'}Rs {abs(pnl):,}); stop on the rest -> entry {t['entry']}")
        if t.get("live_entry") is None or t.get("live_exit") is not None:
            return
        try:
            oid = self.b.nfo_order(t["tsym"], t["token"], "SELL", qh, self._bid_px(t))
            t["half"].update(live_oid=oid, sent=time.time(), tries=0); t["live_state"] = f"booked {qh} on Angel · rest running"
        except Exception as ex:  # noqa: BLE001
            t["half"]["live_error"] = str(ex)[:100]
            self.alert(f"{t['key']}: the 1R booking SELL of {qh} failed ({str(ex)[:80]}) - the full stop stays on Angel", key=f"otr:half:{t['key']}:{t['signal']}")
            return
        so = t.get("live_stop_oid")
        if so:
            try:
                self.b.cancel_order(so, "STOPLOSS")
            except Exception as ex:  # noqa: BLE001
                # 19 Dec 2026 (audit): the old full-size stop is still working - do NOT add a second stop (that left more sell orders than
                # shares). Keep tracking the old one; the 20-second check retries the cancel and then places the stop for the rest.
                t["old_stop_oid"] = so; t["live_state"] = "half booked · old stop not cancelled yet - retrying"
                self.alert(f"{t['key']}: half booked, but the old stop could not be cancelled ({str(ex)[:60]}) - retrying every 20 s",
                           key=f"otr:oldstop:{t['key']}:{t['signal']}")
                return
        self._place_rest_stop(t)

    def _place_rest_stop(self, t):
        try:
            t["live_stop_oid"] = self.b.nfo_order(t["tsym"], t["token"], "SELL", t["lot"], rnd(t["stop"] * 0.95), trigger=t["stop"])
            t["live_stop"] = t["stop"]; t.pop("old_stop_oid", None)
        except Exception as ex:  # noqa: BLE001
            t["live_stop_oid"] = None; t["live_state"] = "NO STOP on Angel for the rest"; t.pop("old_stop_oid", None)
            self.alert(f"{t['key']}: half booked, but the new stop for the rest ({t['lot']} at {t['stop']}) was NOT placed - put it in Angel now", key=f"otr:nostop3:{t['key']}:{t['signal']}")

    def _live_restop(self, t, px):
        """26 Nov 2026: move the Angel stop up to the trailed 2-ATR stop (cancel + new stop-limit), only when it rose at least
        restop_pct of the entry and is still under the price. A failure keeps the old stop and alerts."""
        old = t.get("live_stop")
        if not t.get("live_stop_oid") or t.get("old_stop_oid") or old is None or t.get("live_exit") is not None or not (t["stop"] < px):
            return
        if t["stop"] < old + max(CFG["tick"], CFG["restop_pct"] * t["entry"]):
            return
        try:
            self.b.cancel_order(t["live_stop_oid"], "STOPLOSS")
        except Exception as ex:  # noqa: BLE001
            self.alert(f"{t['key']}: could not move the stop on Angel ({str(ex)[:80]}); the old stop {old} stays", key=f"otr:restop:{t['key']}:{t['stop']}")
            return
        try:
            t["live_stop_oid"] = self.b.nfo_order(t["tsym"], t["token"], "SELL", t["lot"], rnd(t["stop"] * 0.95), trigger=t["stop"])
            t["live_stop"] = t["stop"]; self.note(f"{t['key']} stop on Angel raised {old} -> {t['stop']} (2 ATR trail)")
        except Exception as ex:  # noqa: BLE001
            t["live_stop_oid"] = None; t["live_state"] = "NO STOP on Angel"
            self.alert(f"{t['key']}: old stop cancelled but the new stop {t['stop']} was NOT placed - put it in Angel now", key=f"otr:nostop2:{t['key']}:{t['stop']}")

    def _cancel(self, t, why):
        t["state"] = "cancelled"; t["why"] = why
        if t.get("oid") and t.get("live_entry") is None:
            self._cancel_buy(t)
        self.note(f"{t['key']} cancelled: {why}")

    def _cancel_buy(self, t):
        """19 Dec 2026 (audit): withdraw a live buy. Until Angel shows it cancelled / rejected, it stays watched (watch_fills): a fill
        that comes after the trade ended is sold at once, with an alert. A failed cancel now alerts (it used to be silent)."""
        t["cancel_pending"] = True
        try:
            self.b.cancel_order(t["oid"], "NORMAL" if t.get("mid_entry") else "STOPLOSS"); t["live_state"] = "live buy cancelled"
        except Exception as ex:  # noqa: BLE001
            t["live_state"] = f"CANCEL FAILED - retrying: {str(ex)[:80]}"
            self.alert(f"{t['key']}: could not cancel the live buy on Angel ({str(ex)[:60]}) - retrying; if it fills it is sold at once",
                       key=f"otr:cxl:{t['key']}:{t['signal']}")

    def _close(self, t, px, at, why):
        t.update(state="closed", exit=round(px, 2), exit_at=at, why=why, upnl=None, closed_wall=time.time())
        t["pnl"] = round((t["exit"] - t["entry"] - 0.01 * t["entry"]) * t["lot"]) + int((t.get("half") or {}).get("pnl") or 0)
        if t.get("oid") and t.get("live_entry") is None:            # the live buy never filled: withdraw it
            self._cancel_buy(t)
        self.note(f"{t['key']} sold (paper) {t['exit']} - {why}: {'+' if t['pnl'] >= 0 else '-'}Rs {abs(t['pnl']):,}")
        if t.get("live_entry") is not None and t.get("live_exit") is None:
            t["hist_due"] = True                                     # written when Angel's sell fills (paper vs live record)
        else:
            self._hist(t)

    def _hist(self, t):
        t["hist_due"] = False
        try:
            with open(self.hp, "a") as f:
                f.write(json.dumps({k: t.get(k) for k in ("key", "symbol", "side", "signal", "filled_at", "entry", "exit", "exit_at", "why",
                                                           "pnl", "lot", "live", "live_entry", "live_exit", "pcr_q", "half", "skip_live",
                                                           "token", "tsym", "trigger", "stop", "stop0")} | {"day": self.st["day"]}) + "\n")
        except Exception:  # noqa: BLE001
            pass

    def _live_exit(self, t, om):
        """the paper trade closed (2 ATR trail / 15:15 / stop / Square off all): sell the live lot with a limit 2% under the last price,
        re-priced each cycle until Angel fills it.
        26 Nov 2026 (Amritpal: "square off all should first square off position and then cancel order immediately" - the old order
        cancelled the stop first, the sell did not go through, and the lot sat on Angel with no stop):
          1. the SELL goes first, while the stop is still on Angel; 2. only once Angel has accepted that sell is the stop cancelled
          (same call, a second later); 3. a sell Angel refuses leaves the stop in place and alerts.
        Sells only what Angel's position book still holds (a lot closed by hand gets no sell: no accidental short); position book
        unreadable -> nothing sent this cycle. If the stop filled in the moment between the two, the app alerts to buy back."""
        if t.get("live_exit") is not None:
            return
        so, eo = t.get("live_stop_oid"), t.get("live_exit_oid")
        st = lambda oid: str(((om or {}).get(oid) or {}).get("status", "")).lower()  # noqa: E731
        for oid, how, px in ((so, "stopped on Angel", t.get("stop")), (eo, "sold on Angel", t.get("exit"))):
            if oid and st(oid) == "complete":
                t["live_exit"] = (om[oid].get("avg") or px); t["live_state"] = how
                if so and oid == eo and not t.get("stop_cancelled") and st(so) not in ("cancelled", "rejected"):
                    try:
                        self.b.cancel_order(so, "STOPLOSS"); t["stop_cancelled"] = True
                    except Exception as ex:  # noqa: BLE001
                        self.alert(f"{t['key']}: sold, but the old stop could not be cancelled - cancel it in Angel: {str(ex)[:60]}", key=f"otr:stopleft:{t['key']}:{t['signal']}")
                if t.get("hist_due"):
                    self._hist(t)
                return
        if (so or eo) and om is None:                       # order book not visible: wait, never risk a double sell
            return
        wait = CFG.get("exit_mid_secs") if t.get("exit_tries", 0) == 0 and CFG.get("exit_mid_secs") else 60
        if eo and st(eo) not in ("cancelled", "rejected") and time.time() - t.get("exit_sent", 0) < wait:
            return                                          # 1 Dec 2026: a working sell is re-priced once a minute, not sooner
        if eo and st(eo) not in ("cancelled", "rejected"):  # earlier sell still working: withdraw it before re-pricing
            try:
                self.b.cancel_order(eo, "NORMAL")
            except Exception as ex:  # noqa: BLE001
                t["live_state"] = f"could not re-price the sell - check Angel: {str(ex)[:80]}"; return
        try:
            held = sum(int(p.get("netqty") or 0) for p in (self.b.fo_positions() or []) if str(p.get("tsym")) == str(t["tsym"]))
        except Exception as ex:  # noqa: BLE001
            t["live_state"] = f"position book unreadable - not selling this cycle: {str(ex)[:60]}"
            self.alert(f"{t['key']}: could not read Angel positions, live sell held back - check Angel", key=f"otr:posfail:{t['key']}:{t['signal']}")
            return
        if held <= 0:
            t["live_exit"] = t.get("exit"); t["live_state"] = "already closed in Angel (no sell sent)"; t["live_exit_manual"] = True
            if so and not t.get("stop_cancelled") and st(so) not in ("cancelled", "rejected", "complete"):
                try:
                    self.b.cancel_order(so, "STOPLOSS"); t["stop_cancelled"] = True
                except Exception:  # noqa: BLE001
                    pass
            if t.get("hist_due"):
                self._hist(t)
            return
        try:
            t["exit_tries"] = t.get("exit_tries", -1) + 1; t["exit_sent"] = time.time()
            px = self._bid_px(t, t["exit_tries"])
            t["live_exit_oid"] = self.b.nfo_order(t["tsym"], t["token"], "SELL", min(t["lot"], held), px); t["live_state"] = f"sell order on Angel at {px}"
        except Exception as ex:  # noqa: BLE001
            t["live_state"] = f"SELL FAILED - stop kept on Angel; close it in Angel: {str(ex)[:80]}"
            self.alert(f"{t['key']}: the live SELL failed (stop still on Angel) - close it in Angel: {str(ex)[:80]}", key=f"otr:sellfail:{t['key']}:{t['signal']}")
            return
        if so and not t.get("stop_cancelled") and st(so) not in ("cancelled", "rejected", "complete"):
            try:
                self.b.cancel_order(so, "STOPLOSS"); t["stop_cancelled"] = True
            except Exception as ex:  # noqa: BLE001
                self.alert(f"{t['key']}: sell sent, but the stop could not be cancelled - cancel it in Angel now: {str(ex)[:60]}", key=f"otr:stopleft:{t['key']}:{t['signal']}")
            try:                                             # the stop filled in the second between the two: both may fill -> short
                om2 = self.b.order_map()
                if str((om2.get(so) or {}).get("status", "")).lower() == "complete":
                    self.alert(f"{t['key']}: the stop filled while the square-off sell was going in - check Angel, buy back any short", key=f"otr:double:{t['key']}:{t['signal']}")
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ app
    def stop_today(self):
        with self.lock:
            self.st["stopped"] = True; self.note("stopped for today from the app"); self._save()

    def flat_all(self):
        """square off everything open now (paper at the last price; live with a sell limit)."""
        with self.lock:
            try:
                om = self.b.order_map()
            except Exception:  # noqa: BLE001
                om = None
            for t in self.st["trades"]:
                if t["state"] == "pending":
                    self._cancel(t, "square-off from the app")
                elif t["state"] == "open":
                    t["urgent"] = True
                    self._close(t, t.get("now") or t["entry"], now_ist().strftime("%Y-%m-%dT%H:%M"), "square-off from the app")
                if t["state"] == "closed" and t.get("live_entry") is not None and t.get("live_exit") is None:
                    self._live_exit(t, om)
            self.st["stopped"] = True; self._save()

    def status(self):
        hist = []
        try:
            for line in open(self.hp):
                try:
                    hist.append(json.loads(line))
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
        days = {}
        cmp = dict(n=0, paper=0, live=0, slip_in=[], slip_out=[], unfilled=0)   # paper vs live on the trades that went live (gross, no cost)
        for h in hist:
            d = days.setdefault(h["day"], dict(day=h["day"], n=0, pnl=0, wins=0, live_pnl=0, live_n=0, paper_on_live=0))
            d["n"] += 1; d["pnl"] += h.get("pnl") or 0; d["wins"] += (h.get("pnl") or 0) > 0
            if h.get("live") and h.get("live_entry") is None:
                cmp["unfilled"] += 1
            if h.get("live_entry") is not None and h.get("live_exit") is not None:
                lot = h.get("lot") or 0; lp = round((h["live_exit"] - h["live_entry"]) * lot); pp = round((h["exit"] - h["entry"]) * lot)
                hf = h.get("half") or {}                                 # 27 Nov 2026: the half booked at 1R (live fill not tracked: paper price)
                if hf.get("qty"):
                    lp += round((hf["px"] - h["live_entry"]) * hf["qty"]); pp += round((hf["px"] - h["entry"]) * hf["qty"])
                d["live_pnl"] += lp; d["live_n"] += 1; d["paper_on_live"] += pp
                cmp["n"] += 1; cmp["paper"] += pp; cmp["live"] += lp
                if h.get("entry"):
                    cmp["slip_in"].append((h["live_entry"] / h["entry"] - 1) * 100)
                if h.get("exit"):
                    cmp["slip_out"].append((h["live_exit"] / h["exit"] - 1) * 100)
        avg = lambda L: round(sum(L) / len(L), 2) if L else None  # noqa: E731
        cmp = dict(n=cmp["n"], paper=cmp["paper"], live=cmp["live"], diff=cmp["live"] - cmp["paper"], unfilled=cmp["unfilled"],
                   entry_slip_pct=avg(cmp["slip_in"]), exit_slip_pct=avg(cmp["slip_out"]))
        D = sorted(days.values(), key=lambda x: x["day"])
        return dict(live=self.live(), day=self.st.get("day"), stopped=self.st.get("stopped"), trades=self.st.get("trades", []),
                    notes=self.st.get("notes", [])[-12:], blk=self.st.get("blk", {}), blk_week=self.blk_week(), day_pnl=self.day_pnl(), open=self._open_count(), cfg=CFG,
                    universe=len(self.uni or []), last_cycle=self.last_cycle, last_error=self.last_error,
                    asx=asx_clue() if now_ist().hour < 16 else None, stage=self.stage, stage_at=self.stage_at, cycle_secs=self.cycle_secs, ready=self.warm_day == str(now_ist().date()),
                    feed=dict(age=round(time.time() - self.feed_ok) if self.feed_ok else None, n=self.feed_n, err=self.feed_err), running=bool(self.thread and self.thread.is_alive()),
                    watcher=bool(self.fast and self.fast.is_alive()),
                    history=dict(days=len(D), trades=sum(d["n"] for d in D), pnl=sum(d["pnl"] for d in D),
                                 wins=sum(d["wins"] for d in D), up_days=sum(d["pnl"] > 0 for d in D), live_pnl=sum(d["live_pnl"] for d in D),
                                 by_day=D[-15:], compare=cmp))
