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
        except Exception as ex:  # noqa: BLE001
            try:
                msg = self.dcx.explain(ex, c.get("inr")) if hasattr(self.dcx, "explain") else str(ex)[:180]
            except Exception:  # noqa: BLE001
                msg = str(ex)[:180]
            self.note(f"{coin} LIVE ERROR ({self.LIVE_NAME}): {msg} - check the CoinDCX app", push=True)
            return
        # 19 Dec 2026 (audit): the order went in - from here the position is RECORDED first, so the bot never forgets it. The position
        # is looked for a few times (CoinDCX can take a moment); a stop that cannot be set after retries -> the position is closed.
        st = self._rd(coin, stop)
        self._lpos()[coin] = dict(side=side, qty=q, id=None, avg=None, stop=st, t=int(time.time()), unconfirmed=True)
        self._live_confirm(coin, tries=4)

    def _live_confirm(self, coin, tries=1):
        """an order whose position (or stop) is not confirmed yet: find the position, set its stop; give up after 10 minutes."""
        lp = self._lpos().get(coin)
        if not lp or not lp.get("unconfirmed"):
            return
        p = None
        for k in range(tries):
            if k:
                time.sleep(2)
            try:
                p = self.dcx.position(self.PAIR[coin])
            except Exception:  # noqa: BLE001
                p = None
            if p and abs(float(p.get("active_pos") or 0)) > 0:
                break
            p = None
        if not p:
            if time.time() - lp["t"] > 600:
                self._lpos().pop(coin, None)
                self.note(f"{coin} LIVE ({self.LIVE_NAME}): order sent 10 min ago but no position on CoinDCX - live is flat; check the CoinDCX app", push=True)
            elif not lp.get("warned"):
                lp["warned"] = True
                self.note(f"{coin} LIVE ({self.LIVE_NAME}): order sent, position not visible on CoinDCX yet - checking again every minute", push=True)
            return
        lp.update(id=p["id"], avg=p.get("avg_price"))
        for k in range(2):
            try:
                self.dcx.set_stop(p["id"], lp["stop"]); lp.pop("unconfirmed", None); lp.pop("warned", None)
                self.note(f"{coin} LIVE ({self.LIVE_NAME}): {'bought' if lp['side'] > 0 else 'sold'} {lp['qty']} {coin} on CoinDCX at "
                          f"~${float(p.get('avg_price') or 0):,.2f}, stop-market ${lp['stop']:,.2f}", push=True)
                return
            except Exception as ex:  # noqa: BLE001
                err = str(ex)[:140]
        self.note(f"{coin} LIVE ERROR ({self.LIVE_NAME}): CoinDCX refused the stop ({err}) - closing the position so it is never left without one", push=True)
        lp.pop("unconfirmed", None); self._live_close(coin, "the stop could not be set")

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
            # 19 Dec 2026 (audit): a failed close is retried every minute (_live_check) until CoinDCX shows flat
            first = not lp.get("close_pending")
            lp.update(close_pending=why, cp_at=time.time())
            self.note(f"{coin} LIVE ERROR closing ({self.LIVE_NAME}): {str(ex)[:180]} - retrying every minute; close it in the CoinDCX app if it persists",
                      push=first)

    def _live_stop(self, coin, stop):
        lp = self._lpos().get(coin)
        if not lp or lp.get("unconfirmed") or lp.get("close_pending"):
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
            first = not lp.get("close_pending")
            lp.update(close_pending="after the paper stop", cp_at=time.time())
            self.note(f"{coin} LIVE ERROR after the stop ({self.LIVE_NAME}): {str(ex)[:160]} - retrying every minute; check the CoinDCX app", push=first)

    def _live_check(self, coin):
        """every pass: finish an unconfirmed entry, retry a failed close (once a minute). Every 5 minutes: a live position that
        disappeared on CoinDCX (stopped there, or closed by hand) -> live is flat."""
        lp = self._lpos().get(coin)
        if not lp or not self.dcx.has_keys():
            return
        if lp.get("unconfirmed"):
            if time.time() - lp.get("cf_at", 0) >= 60:
                lp["cf_at"] = time.time(); self._live_confirm(coin)
            return
        if lp.get("close_pending"):
            if time.time() - lp.get("cp_at", 0) >= 60:
                self._live_close(coin, lp["close_pending"])
            return
        if time.time() - lp.get("chk", 0) < 300:
            return
        lp["chk"] = time.time()
        try:
            p = self.dcx.position(self.PAIR[coin])
        except Exception:  # noqa: BLE001
            return
        if not p or abs(float(p.get("active_pos") or 0)) == 0:
            self.note(f"{coin} LIVE ({self.LIVE_NAME}): no position on CoinDCX any more - live is flat until the next entry", push=True)
            self._lpos().pop(coin, None)

    def live_holds(self, coin):
        """19 Dec 2026 (audit): True while this bot still tracks a live CoinDCX position on the coin (even if its switch is OFF)."""
        return coin in (self.st.get("lpos") or {})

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
