"""16 Dec 2026 (Amritpal: "can you backtest option trader on S&P option" -> "do both"). Read-only data collection for a later
backtest of the option trader on SPY options: no orders, ever.

Each US trading day at 15:50 New York the server saves today's 5-minute candles of
  - SPY and QQQ (the index filter: both must be with the trade, like Nifty + Bank Nifty), and
  - every SPY call and put on whole-dollar strikes from (day's low - 3) to (day's high + 3), for the two nearest expiries
    (0DTE / next day) and the next Friday weekly,
to DATA/us_optlog/YYYY-MM-DD.json.gz. Candles come from moomoo OpenD: subscribe 5-minute candles in batches, read them with
get_cur_kline, unsubscribe after a minute (moomoo needs a subscription to stay at least a minute). One probe, once only: whether
moomoo returns older 5-minute history of an option (request_history_kline uses the 30-day history quota, so it is asked once).
Data stays on the server (moomoo's data, not republished)."""
import gzip, json, math, os, threading, time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
RUN_AT = (15, 50)


def now_et():
    return datetime.now(ET)


def strikes_for(low, high, pad=3):
    return list(range(int(math.floor(low)) - pad, int(math.ceil(high)) + pad + 1))


def pick_expiries(exps, today):
    """the two nearest expiries on/after today plus the first Friday after today (de-duplicated, sorted)."""
    E = sorted(e for e in exps if e >= today)
    out = list(E[:2]); fri = [e for e in E if e.weekday() == 4 and e > today]
    if fri and fri[0] not in out:
        out.append(fri[0])
    return sorted(out)


class OptLog:
    def __init__(self, mm_factory, data_dir, log=lambda *a, **k: None):
        self.mm_factory = mm_factory            # -> (module, quote context)
        self.dir = os.path.join(data_dir, "us_optlog"); os.makedirs(self.dir, exist_ok=True)
        self.log = log; self.lock = threading.Lock(); self.busy = False
        self.sf = os.path.join(self.dir, "state.json")
        try:
            self.st = json.load(open(self.sf))
        except Exception:  # noqa: BLE001
            self.st = {}

    def _save(self):
        json.dump(self.st, open(self.sf, "w"), indent=1)

    def due(self, t=None):
        t = t or now_et()
        return t.weekday() < 5 and (t.hour, t.minute) >= RUN_AT and t.hour < 16 and self.st.get("done") != t.date().isoformat() and not self.busy

    def maybe_run(self, t=None):
        if self.due(t):
            self.busy = True
            threading.Thread(target=self._run_safe, daemon=True).start()

    def _run_safe(self):
        try:
            self.run()
        except Exception as ex:  # noqa: BLE001
            self.st["last_error"] = f"{now_et():%Y-%m-%d %H:%M} {str(ex)[:300]}"; self._save(); self.log("us_optlog_error", error=str(ex)[:300])
        finally:
            self.busy = False

    @staticmethod
    def _bars(df):
        return [[str(r.time_key)[11:16], float(r.open), float(r.high), float(r.low), float(r.close), float(r.volume)] for r in df.itertuples()]

    def run(self, today=None, wait=61):
        with self.lock:
            m, q = self.mm_factory()
            try:
                today = today or now_et().date(); K5 = m.KLType.K_5M; out = dict(date=str(today), under={}, opt={}, errors=[])
                ret, s = q.get_market_snapshot(["US.SPY"])
                if ret != m.RET_OK:
                    raise RuntimeError(f"snapshot: {s}")
                lo, hi = float(s.iloc[0].low_price), float(s.iloc[0].high_price)
                ret, ex = q.get_option_expiration_date(code="US.SPY")
                if ret != m.RET_OK:
                    raise RuntimeError(f"expiries: {ex}")
                exps = pick_expiries([date.fromisoformat(str(x)[:10]) for x in ex.strike_time], today)
                want = set(strikes_for(lo, hi)); codes = {}
                for e in exps:
                    ret, ch = q.get_option_chain(code="US.SPY", start=str(e), end=str(e))
                    if ret != m.RET_OK:
                        out["errors"].append(f"chain {e}: {str(ch)[:100]}"); continue
                    for r in ch.itertuples():
                        k = float(r.strike_price)
                        if k == int(k) and int(k) in want:
                            codes[r.code] = dict(k=k, typ="C" if "CALL" in str(r.option_type).upper() else "P", exp=str(e))
                allc = ["US.SPY", "US.QQQ"] + sorted(codes)
                for i in range(0, len(allc), 100):
                    part = allc[i:i + 100]
                    ret, err = q.subscribe(part, [m.SubType.K_5M], subscribe_push=False)
                    if ret != m.RET_OK:
                        out["errors"].append(f"subscribe: {str(err)[:200]}"); continue
                    t0 = time.time()
                    for c in part:
                        ret, df = q.get_cur_kline(c, 100, K5)
                        if ret != m.RET_OK:
                            out["errors"].append(f"{c}: {str(df)[:80]}"); continue
                        df = df[df.time_key.astype(str).str[:10] == str(today)]
                        if c in ("US.SPY", "US.QQQ"):
                            out["under"][c[3:]] = self._bars(df)
                        else:
                            out["opt"][c] = dict(**codes[c], bars=self._bars(df))
                    time.sleep(max(0, wait - (time.time() - t0)))
                    q.unsubscribe(part, [m.SubType.K_5M])
                if not self.st.get("probe") and codes:          # once: does moomoo give older option history?
                    c = sorted(codes, key=lambda x: (codes[x]["exp"], abs(codes[x]["k"] - (lo + hi) / 2)))[-1]
                    try:
                        ret, df, _ = q.request_history_kline(c, start=str(today - timedelta(days=10)), end=str(today), ktype=K5, max_count=1000)
                        days = sorted({str(x)[:10] for x in df.time_key}) if ret == m.RET_OK else []
                        self.st["probe"] = dict(code=c, ok=ret == m.RET_OK, days=days, msg=None if ret == m.RET_OK else str(df)[:200])
                    except Exception as ex_:  # noqa: BLE001
                        self.st["probe"] = dict(code=c, ok=False, msg=str(ex_)[:200])
                nb = sum(1 for v in out["opt"].values() if v["bars"])
                with gzip.open(os.path.join(self.dir, f"{today}.json.gz"), "wt") as f:
                    json.dump(out, f)
                self.st.update(done=str(today), last=dict(date=str(today), expiries=[str(e) for e in exps], contracts=len(codes), with_bars=nb,
                                                          spy_bars=len(out["under"].get("SPY", [])), errors=out["errors"][:5]))
                self._save(); self.log("us_optlog", date=str(today), contracts=len(codes), with_bars=nb, errors=len(out["errors"]))
                return out
            finally:
                q.close()

    def status(self):
        days = sorted(f[:10] for f in os.listdir(self.dir) if f.endswith(".json.gz"))
        return dict(days=days, n=len(days), last=self.st.get("last"), probe=self.st.get("probe"), last_error=self.st.get("last_error"), busy=self.busy)
