"""MCX Top Bottom replayed on REAL Angel 1-minute bars of the MCX contracts the live bots trade (29 Nov 2026, Amritpal: "Why you are
using hourly bars" -> "Yes backtesting should be on same parameters for a strategy").

Same parameters as the live MCX bots (deploy/tb_mcx_setup.sh config.json, tools/angel/run_bot.py mcx_history, tools/angel/tb_live.py):
  contract   the bot's reference contract = earliest expiry on/after today + 5 days (roll_days 5), and the one after it
  levels     last top / bottom of that contract's own Angel DAILY closes (1-day turns), known at the previous close
  buffer     0.05% beyond the level; entry-day stop 1% live all day; later days the opposite system point, max 2%; breakeven after +2%
  gap        a day opening > 1% beyond a level does not trade it; each level once; event exits off
  sides      crude both sides (stop at the system point reverses); silver / natural gas buy only while the previous close is above its
             200-day average (not applied while the contract has < 200 days of history, as the bot); gold buy only
  limits     at most 2 entries a day (the engine never takes more: entry + one reversal); the Rs 5,000 daily loss limit is not modelled
Columns on the SAME Angel data: minute (the real order of events), hourly (the same minutes grouped into 60-minute bars - the 29 Nov
honest re-check's method), daily "stop" (old generous booking) and daily "intraday" (worst case). Cost 0.06% a round trip.
Angel serves only live contracts, so the window is each contract's life so far (a few months). Data only - no orders, no settings.
Results: DATA/research/tbmcx/results.json, /api/research/tbmcx/summary (statistics only)."""
import json
import os
import sys
import threading
import time
from datetime import date, datetime, timedelta

VERSION = 1
HERE = os.path.dirname(os.path.abspath(__file__))
SLEEVES = {"CRUDEOILM": dict(long_only=False, trend=False), "SILVERMIC": dict(long_only=True, trend=True),
           "NATGASMINI": dict(long_only=True, trend=True), "GOLDPETAL": dict(long_only=True, trend=False)}
BPCT, COST, ROLL = 0.05, 0.0006, 5


def _ist():
    return datetime.utcnow() + timedelta(hours=5, minutes=30)


def _nse_hours():
    t = _ist()
    return t.weekday() < 5 and (9, 0) <= (t.hour, t.minute) <= (15, 45)


# ------------------------------------------------------------------ pure analysis
def _days(rows):
    days = {}
    for r in sorted(rows):
        days.setdefault(r[0][:10], []).append(r)
    return days


def _hourly(days):
    out = {}
    for d, bars in days.items():
        hb = {}
        for (t, o, h, l, c) in bars:
            k = t[:13]
            if k not in hb:
                hb[k] = [k, o, h, l, c]
            else:
                x = hb[k]; x[2] = max(x[2], h); x[3] = min(x[3], l); x[4] = c
        out[d] = [tuple(v) for _, v in sorted(hb.items())]
    return out


def _stats(trades):
    """trades: [(entry_day, side, entry, exit_day, exit, why)] -> compounded % on contract value after cost."""
    e, pk, dd, w = 1.0, 1.0, 0.0, 0
    for t in trades:
        r = t[1] * (t[4] / t[2] - 1) - COST
        e *= 1 + r; pk = max(pk, e); dd = min(dd, e / pk - 1); w += r > 0
    return dict(n=len(trades), won=w, ret=round((e - 1) * 100, 2), dd=round(dd * 100, 2))


def analyse(raw):
    """raw: {tsym: dict(name, expiry, daily=[(d,o,h,l,c)], minutes=[(t,o,h,l,c)])}"""
    import pandas as pd
    sys.path.insert(0, HERE); sys.path.insert(0, os.path.dirname(HERE))
    import tb_min_bt as mb
    import topbottom_backtest as tbb
    out = dict(version=VERSION, built=_ist().isoformat(timespec="minutes"), method=__doc__.split("\n\n")[0][:300], contracts={})
    for tsym, R in raw.items():
        cfg = SLEEVES[R["name"]]
        days = {d: v for d, v in _days([tuple(x) for x in R["minutes"]]).items() if len(v) >= 30}
        dly = {x[0]: x for x in R["daily"]}
        D = sorted(d for d in days if d in dly)
        if len(D) < 20:
            out["contracts"][tsym] = dict(name=R["name"], expiry=R["expiry"], note=f"only {len(D)} days with minute + daily data"); continue
        days = {d: days[d] for d in D}
        closes = {d: dly[d][4] for d in D}
        # levels from the contract's own daily closes, as the bot: replace each day's last minute close with Angel's daily close
        for d in D:
            b = list(days[d][-1]); b[4] = closes[d]; days[d] = days[d][:-1] + [tuple(b)]
        alld = sorted(dly)
        cl = pd.Series([dly[d][4] for d in alld], index=alld)
        long_ok = None
        if cfg["trend"]:
            long_ok = {}
            for d in D:
                prev = cl[cl.index < d]
                long_ok[d] = True if len(prev) < 200 else bool(prev.iloc[-1] > prev.iloc[-200:].mean())
        res = dict(name=R["name"], expiry=R["expiry"], first=D[0], last=D[-1], days=len(D),
                   trend_days_blocked=(sum(1 for v in long_ok.values() if not v) if long_ok else None))
        tr_m, op_m = mb.minute_engine(days, 0.0, cfg["long_only"], bpct=BPCT, long_ok=long_ok)
        tr_h, op_h = mb.minute_engine(_hourly(days), 0.0, cfg["long_only"], bpct=BPCT, long_ok=long_ok)
        res["minute"] = _stats(tr_m); res["hourly"] = _stats(tr_h)
        df = pd.DataFrame([dly[d][1:] for d in D], columns=["Open", "High", "Low", "Close"], index=pd.to_datetime(D))
        for fill in ("stop", "intraday"):
            t = tbb.run_live(df, tbb.Params(buffer_pct=BPCT, buffer_pts=0, event_exit=False, long_only=cfg["long_only"], day_sl_pct=1,
                                            max_sl_pct=2, be_pct=2, gap_pct=1, day_sl_fill=fill))
            t = t[~t.Open]
            if long_ok is not None and len(t):
                t = t[[not (r.Side == "BUY") or long_ok.get(str(r.EntryDate)[:10], True) for r in t.itertuples()]]
            res["daily_" + fill] = _stats([(str(r.EntryDate)[:10], 1 if r.Side == "BUY" else -1, r.Entry, str(r.ExitDate)[:10], r.Exit, r.Reason)
                                           for r in t.itertuples()])
        res["same_trades"] = len({(t[0], t[1]) for t in tr_m} & {(t[0], t[1]) for t in tr_h})
        fmt = lambda tr: [dict(entry_day=t[0], side="BUY" if t[1] > 0 else "SELL", entry=round(t[2], 2), exit_day=t[3], exit=round(t[4], 2),  # noqa: E731
                               why=t[5], pct=round(t[1] * (t[4] / t[2] - 1) * 100, 2)) for t in tr]
        res["minute_trades"] = fmt(tr_m); res["hourly_trades"] = fmt(tr_h)
        res["open_minute"] = fmt([(*op_m, D[-1], closes[D[-1]], "open")])[0] if op_m else None
        out["contracts"][tsym] = res
    return json.loads(json.dumps(out, default=lambda o: o.item() if hasattr(o, "item") else str(o)))


# ------------------------------------------------------------------ server job
class TbMcxMin:
    def __init__(self, broker, data_dir, log=print):
        self.b, self.log = broker, log
        self.dir = os.path.join(data_dir, "research", "tbmcx"); os.makedirs(self.dir, exist_ok=True)
        self.sp = os.path.join(self.dir, "state.json")
        try:
            self.st = json.load(open(self.sp))
        except Exception:  # noqa: BLE001
            self.st = dict(state="idle", progress="")
        self.thread = None

    def _save(self):
        json.dump(self.st, open(self.sp, "w"))

    def status(self):
        try:
            res = json.load(open(os.path.join(self.dir, "results.json")))
        except Exception:  # noqa: BLE001
            res = None
        return dict(self.st, running=bool(self.thread and self.thread.is_alive()), results=res)

    def start(self):
        if self.thread and self.thread.is_alive():
            return False
        self.st.update(state="running", started=_ist().isoformat(timespec="minutes")); self._save()
        self.thread = threading.Thread(target=self._run, daemon=True); self.thread.start()
        return True

    def _candles(self, tok, interval, a, b):
        while _nse_hours():
            self.st["progress"] = "paused for NSE market hours"; self._save(); time.sleep(300)
        api = self.b._session()
        r = self.b._call(api.getCandleData, dict(exchange="MCX", symboltoken=tok, interval=interval,
                                                 fromdate=a.strftime("%Y-%m-%d 09:00"), todate=b.strftime("%Y-%m-%d 23:59")), tries=3) or {}
        time.sleep(0.7)
        return [(str(x[0])[:16], float(x[1]), float(x[2]), float(x[3]), float(x[4])) for x in (self.b._data(r) or [])]

    def _contracts(self):
        today = _ist().date(); ref = today + timedelta(days=ROLL); out = []
        M = self.b._master()
        for name in SLEEVES:
            cs = []
            for x in M:
                if x.get("exch_seg") == "MCX" and x.get("name") == name and str(x.get("instrumenttype", "")).startswith("FUT"):
                    try:
                        e = datetime.strptime(x["expiry"], "%d%b%Y").date()
                    except Exception:  # noqa: BLE001
                        continue
                    if e >= ref:
                        cs.append((e, x["symbol"], str(x["token"])))
            out += [(name, *c) for c in sorted(cs)[:2]]          # the bot's reference contract and the next one
        return out

    def _run(self):
        try:
            raw = {}
            end = _ist().date() - timedelta(days=1)
            for name, exp, tsym, tok in self._contracts():
                self.st["progress"] = f"{tsym}: daily candles"; self._save()
                daily = []
                for k in range(3):
                    e = end - timedelta(days=600 * k); s0 = e - timedelta(days=599)
                    got = [(x[0][:10], *x[1:]) for x in self._candles(tok, "ONE_DAY", s0, e)]
                    daily = got + daily
                    if len(got) < 300:
                        break
                daily = sorted({x[0]: x for x in daily}.values())
                mins = []
                if daily:
                    d = date.fromisoformat(daily[0][0])
                    while d <= end:
                        d1 = min(end, d + timedelta(days=29))
                        self.st["progress"] = f"{tsym}: minutes to {d1}"; self._save()
                        try:
                            mins += self._candles(tok, "ONE_MINUTE", d, d1)
                        except Exception as ex:  # noqa: BLE001
                            self.log("tbmcx_fetch_error", tsym=tsym, error=str(ex)[:160]); time.sleep(10)
                        d = d1 + timedelta(days=1)
                raw[tsym] = dict(name=name, expiry=str(exp), daily=daily, minutes=sorted(set(mins)))
                self.st.setdefault("fetched", {})[tsym] = dict(daily=len(daily), minutes=len(raw[tsym]["minutes"]),
                                                               first=daily[0][0] if daily else None)
            json.dump(raw, open(os.path.join(self.dir, "raw.json"), "w"))
            self.st["progress"] = "analysing"; self._save()
            res = analyse(raw)
            json.dump(res, open(os.path.join(self.dir, "results.tmp.json"), "w"))
            os.replace(os.path.join(self.dir, "results.tmp.json"), os.path.join(self.dir, "results.json"))
            self.st.update(state="done", finished=_ist().isoformat(timespec="minutes"), progress="done", version=VERSION)
        except Exception as ex:  # noqa: BLE001
            import traceback
            self.st.update(state="error", progress=(str(ex) + " | " + traceback.format_exc()[-500:])[:900]); self.log("tbmcx_error", error=str(ex)[:200])
        self._save()
