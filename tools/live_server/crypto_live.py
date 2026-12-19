"""LIVE mirror on CoinDCX futures for the crypto paper books (29 Nov 2026, Amritpal: "setup ON LIVE and Paper" for the UT Bot and the
Kalman Bands books, crypto_ut.py / crypto_kb.py). Same mechanics as the Top Bottom crypto bot (crypto_tb.py):
  - per coin, OFF by default; ON needs the CoinDCX API key on the server (deploy/coindcx_keys.sh) and, in the app, the password + LIVE
  - joins at the book's NEXT entry, never in the middle of a paper trade
  - entry: market order of (Rs per trade / USDTINR / price) coins, rounded down to 0.001; then an exchange stop-market at the book's stop
  - the book raises its stop -> the exchange stop is moved; the book exits on a signal -> the position is closed at market
  - the book's stop is hit -> the exchange stop should have filled; if a position is still there it is closed at market
  - ONE live bot per coin across Top Bottom / UT Bot / Kalman (CoinDCX holds one position per coin): enforced in app.py
The paper book always runs; live only mirrors it."""
import math
import time

import crypto_tb as ct

QSTEP = 0.001


class LiveMirror:
    LIVE_NAME = "bot"
    PAIR = ct.PAIRS                  # coin -> CoinDCX futures pair (a bot may add coins, e.g. SOL)

    def _lcfg(self, coin):
        return self.st.setdefault("live", {}).setdefault(coin, dict(on=False, inr=10000, lev=1))

    def _lpos(self):
        return self.st.setdefault("lpos", {})

    @staticmethod
    def _rd(coin, x):
        return round(x, 1 if coin == "BTC" else 2)

    def _live_open(self, coin, side, px, stop, ts=None):
        c = self._lcfg(coin)
        if not c.get("on") or coin in self._lpos():
            return
        if ts is not None and time.time() - ts > 600:      # catch-up after a restart: never chase an old signal with real money
            self.note(f"{coin} LIVE ({self.LIVE_NAME}): the paper entry was {int((time.time() - ts) / 60)} min ago (server catch-up) - "
                      "no live order; live joins at the next fresh entry", push=True)
            return
        try:
            fx = self.dcx.usdtinr() or 90.0
            q, why = ct.size_qty(c["inr"], fx, px, coin)
            if q < ct.QSTEPS.get(coin, QSTEP):
                self.note(f"{coin} LIVE ({self.LIVE_NAME}): no order - {why}", push=True); return
            self.dcx.market(self.PAIR[coin], "buy" if side > 0 else "sell", q, c.get("lev", 1))
            time.sleep(2)
            p = self.dcx.position(self.PAIR[coin])
            if p and abs(float(p.get("active_pos") or 0)) > 0:
                st = self._rd(coin, stop)
                self.dcx.set_stop(p["id"], st)
                self._lpos()[coin] = dict(side=side, qty=q, id=p["id"], avg=p.get("avg_price"), stop=st, t=int(time.time()))
                self.note(f"{coin} LIVE ({self.LIVE_NAME}): {'bought' if side > 0 else 'sold'} {q} {coin} on CoinDCX at ~${float(p.get('avg_price') or px):,.2f}, "
                          f"stop-market ${st:,.2f}", push=True)
            else:
                self.note(f"{coin} LIVE ({self.LIVE_NAME}): order sent but no position seen on CoinDCX - check the CoinDCX app", push=True)
        except Exception as ex:  # noqa: BLE001
            try:
                msg = self.dcx.explain(ex, c.get("inr")) if hasattr(self.dcx, "explain") else str(ex)[:180]
            except Exception:  # noqa: BLE001
                msg = str(ex)[:180]
            self.note(f"{coin} LIVE ERROR ({self.LIVE_NAME}): {msg} - check the CoinDCX app", push=True)

    def _live_close(self, coin, why):
        lp = self._lpos().get(coin)
        if not lp:
            return
        try:
            p = self.dcx.position(self.PAIR[coin])
            if p and abs(float(p.get("active_pos") or 0)) > 0:
                self.dcx.exit(p["id"])
            self.note(f"{coin} LIVE ({self.LIVE_NAME}): position closed on CoinDCX ({why})", push=True)
            self._lpos().pop(coin, None)
        except Exception as ex:  # noqa: BLE001
            self.note(f"{coin} LIVE ERROR closing ({self.LIVE_NAME}): {str(ex)[:180]} - close it in the CoinDCX app", push=True)

    def _live_stop(self, coin, stop):
        lp = self._lpos().get(coin)
        if not lp:
            return
        st = self._rd(coin, stop)
        if st == lp.get("stop"):
            return
        try:
            self.dcx.set_stop(lp["id"], st); lp["stop"] = st
            self.note(f"{coin} LIVE ({self.LIVE_NAME}): CoinDCX stop moved to ${st:,.2f}")
        except Exception as ex:  # noqa: BLE001
            self.note(f"{coin} LIVE ERROR moving the stop ({self.LIVE_NAME}): {str(ex)[:160]}", push=True)

    def _live_after_stop(self, coin):
        """the paper stop was hit: the exchange stop should have filled; close at market if a position is still open."""
        lp = self._lpos().get(coin)
        if not lp:
            return
        try:
            p = self.dcx.position(self.PAIR[coin])
            if p and abs(float(p.get("active_pos") or 0)) > 0:
                self.dcx.exit(p["id"])
                self.note(f"{coin} LIVE ({self.LIVE_NAME}): paper stop hit but CoinDCX still held the position - closed at market", push=True)
            else:
                self.note(f"{coin} LIVE ({self.LIVE_NAME}): CoinDCX stop filled - live is flat", push=True)
            self._lpos().pop(coin, None)
        except Exception as ex:  # noqa: BLE001
            self.note(f"{coin} LIVE ERROR after the stop ({self.LIVE_NAME}): {str(ex)[:160]} - check the CoinDCX app", push=True)

    def _live_check(self, coin):
        """every 5 minutes: a live position that disappeared on CoinDCX (stopped there, or closed by hand) -> live is flat."""
        lp = self._lpos().get(coin)
        if not lp or time.time() - lp.get("chk", 0) < 300 or not self.dcx.has_keys():
            return
        lp["chk"] = time.time()
        try:
            p = self.dcx.position(self.PAIR[coin])
        except Exception:  # noqa: BLE001
            return
        if not p or abs(float(p.get("active_pos") or 0)) == 0:
            self.note(f"{coin} LIVE ({self.LIVE_NAME}): no position on CoinDCX any more - live is flat until the next entry", push=True)
            self._lpos().pop(coin, None)

    def set_live(self, coin, on, inr=None, lev=None):
        with self.lock:
            c = self._lcfg(coin)
            if inr is not None:
                if not (1000 <= inr <= ct.MAX_INR):
                    raise ValueError(f"size Rs 1,000 - {ct.MAX_INR:,}")
                c["inr"] = int(inr)
            if lev is not None:
                if not (1 <= lev <= ct.MAX_LEV):
                    raise ValueError(f"leverage 1 - {ct.MAX_LEV}")
                c["lev"] = int(lev)
            if on and not self.dcx.has_keys():
                raise ValueError("add the CoinDCX API key on the server first (deploy/coindcx_keys.sh)")
            c["on"] = bool(on)
            self.note(f"{coin} LIVE {'ON' if on else 'OFF'} ({self.LIVE_NAME}): Rs {c['inr']:,} a trade, {c['lev']}x"
                      + ("; joins at the next entry" if on else "; an open CoinDCX position keeps its stop there"))
            self._save()
            return dict(c)

    def live_on(self, coin):
        return bool(((self.st.get("live") or {}).get(coin) or {}).get("on"))

    def live_status(self):
        return dict(keys=self.dcx.has_keys(), live=self.st.get("live") or {}, lpos={k: {x: v for x, v in p.items() if x != "chk"} for k, p in (self.st.get("lpos") or {}).items()})
