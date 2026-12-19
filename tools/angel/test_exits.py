"""27 Nov 2026: exit-safety tests for the Top Bottom futures bot (sell first, stop cancelled after; double fills undone).
    cd tools/angel && python3 -m pytest -q test_exits.py"""
import os
import sys
from datetime import date, timedelta

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.dirname(HERE))
import tb_live as tl  # noqa: E402

tl.time.sleep = lambda s: None


class LiveFake:
    """behaves like the live AngelFutures broker: orders, a resting SL, positions."""
    dry = False

    def __init__(self, held=30):
        self.pos = {"OLD": held}; self.orders = {}; self.n = 0; self.log_ = []; self.refuse_exec = False
        self.stop_fills_too = False; self.refuse_modify = False; self.refuse_stop = False; self.px = 63400.0

    def reference_contract(self, today):
        return "OLD"

    def expiry(self, con):
        return date.today()

    def next_contract(self, con):
        return "NEW"

    def lot_size(self, con):
        return 30

    def net_qty(self):
        return {k: v for k, v in self.pos.items() if v}

    def execute(self, con, side, qty, why, must_fill=False):
        self.log_.append(("exec", con, side, qty, why))
        if self.refuse_exec:
            return None
        self.pos[con] = self.pos.get(con, 0) + (qty if side == "BUY" else -qty)
        if self.stop_fills_too:                       # the resting stop fires in the same moment
            self.stop_fills_too = False
            for oid, o in self.orders.items():
                if o["status"] == "trigger pending" and o["con"] == con:
                    o.update(status="complete", filled=o["qty"], avg=self.px - 50)
                    self.pos[con] += (o["qty"] if o["side"] == "BUY" else -o["qty"])
        return self.px

    def stop_limit(self, con, side, qty, trig):
        self.log_.append(("stop", con, side, qty, round(trig, 2)))
        if self.refuse_stop:
            return None
        self.n += 1; oid = f"S{self.n}"
        self.orders[oid] = dict(con=con, side=side, qty=qty, trig=trig, status="trigger pending", filled=0, avg=0.0)
        return oid

    def modify_stop(self, oid, con, side, qty, trig):
        self.log_.append(("modify", oid, round(trig, 2)))
        if self.refuse_modify:
            return False
        self.orders[oid]["trig"] = trig
        return True

    def order(self, oid):
        o = self.orders.get(oid)
        return dict(status=o["status"], avg=o["avg"], filled=o["filled"], text="") if o else None

    def cancel(self, oid, variety="STOPLOSS"):
        self.log_.append(("cancel", oid))
        if oid in self.orders and self.orders[oid]["status"] == "trigger pending":
            self.orders[oid]["status"] = "cancelled"

    def resting(self):
        return [k for k, o in self.orders.items() if o["status"] == "trigger pending"]


class Q:
    def __init__(self):
        self.msgs = []

    def send(self, m):
        self.msgs.append(m)

    def ask(self, *a):
        pass

    def get(self, *a):
        return True


def day(br, held=30):
    cfg = dict(tl.DEFAULT_CFG) if hasattr(tl, "DEFAULT_CFG") else next(v for v in vars(tl).values() if isinstance(v, dict) and "day_sl_pct" in v)
    cfg = dict(cfg, symbol="BANKNIFTY", lots=1)
    idx = pd.bdate_range(end=date.today() - timedelta(days=1), periods=60)
    hist = pd.DataFrame(dict(Open=63000.0, High=63500.0, Low=62500.0, Close=63000.0), index=idx)
    st = tl.State(); st.lots = 1
    st.pos, st.qty, st.entry, st.entry_date, st.contract = 1, held, 63971.8, str(date.today() - timedelta(days=3)), "OLD"
    st.trades = [dict(EntryDate=st.entry_date, Side="BUY", Entry=63971.8, Fill=63965.0, Contract="OLD", Qty=30)]
    q = Q()
    d = tl.TradingDay(date.today(), hist, st, cfg, br, q, q)
    d.save = lambda: None
    st.backstop_id = br.stop_limit("OLD", "SELL", 30, 62700.0)
    return d, st, q


def test_normal_exit_sells_first_then_cancels():
    br = LiveFake(); d, st, q = day(br)
    d.exit_position("Stop", 63332.0)
    kinds = [x[0] for x in br.log_]
    assert kinds.index("exec") < kinds.index("cancel")
    assert st.pos == 0 and br.pos["OLD"] == 0 and not br.resting()


def test_refused_exit_keeps_the_stop():
    br = LiveFake(); br.refuse_exec = True; d, st, q = day(br)
    d.exit_position("Stop", 63332.0)
    assert st.halted and st.pos == 1 and br.resting() == ["S1"]
    assert "still in place" in " ".join(q.msgs)


def test_double_fill_is_undone():
    br = LiveFake(); br.stop_fills_too = True; d, st, q = day(br)
    d.exit_position("Stop", 63332.0)
    assert br.pos["OLD"] == 0, br.pos                    # the extra short was bought back
    assert any(x[0] == "exec" and x[4] == "Undo double fill" for x in br.log_)
    assert "ALSO filled" in " ".join(q.msgs)


def test_stop_filled_first_no_second_sell():
    br = LiveFake(); d, st, q = day(br)
    br.orders["S1"].update(status="complete", filled=30, avg=62650.0); br.pos["OLD"] = 0
    d.exit_position("Stop", 63332.0)
    assert not any(x[0] == "exec" for x in br.log_) and st.pos == 0 and br.pos["OLD"] == 0


def test_hand_square_off_not_doubled():
    br = LiveFake(held=0); d, st, q = day(br)
    d.exit_position("Stop", 63332.0)
    assert not any(x[0] == "exec" for x in br.log_) and br.pos["OLD"] == 0 and st.pos == 0 and not br.resting()


def test_stop_move_modifies_in_place():
    br = LiveFake(); d, st, q = day(br)
    d.place_backstop(63000.0)
    assert br.log_[-1][0] == "modify" and br.resting() == ["S1"]


def test_stop_move_when_modify_refused_new_first():
    br = LiveFake(); br.refuse_modify = True; d, st, q = day(br)
    d.place_backstop(63000.0)
    kinds = [x[0] for x in br.log_]
    assert kinds[-2:] == ["stop", "cancel"] and br.resting() == ["S2"]


def test_new_stop_refused_old_stays():
    br = LiveFake(); br.refuse_modify = True; d, st, q = day(br)
    br.refuse_stop = True
    d.place_backstop(63000.0)
    assert br.resting() == ["S1"] and st.backstop_id == "S1"


def test_roll_keeps_old_stop_until_out_filled():
    br = LiveFake(); d, st, q = day(br)
    d.roll()
    kinds = [(x[0], x[1]) for x in br.log_]
    assert kinds.index(("exec", "OLD")) < kinds.index(("cancel", "S1")) < kinds.index(("exec", "NEW"))
    assert st.contract == "NEW" and br.pos["OLD"] == 0 and br.pos["NEW"] == 30
    assert [br.orders[k]["con"] for k in br.resting()] == ["NEW"]


def test_roll_out_refused_old_stop_stays():
    br = LiveFake(); br.refuse_exec = True; d, st, q = day(br)
    d.roll()
    assert st.halted and br.resting() == ["S1"] and st.contract == "OLD"


# ---------------------------------------------------------------- 5 Dec 2026: cash mode (signals on the futures, orders in BANKBEES / shares)
class CashFake(LiveFake):
    def __init__(self):
        super().__init__(held=0); self.pos = {}; self.cash = "BANKBEES-EQ"; self.fut_px = 57000.0; self.cash_px = 570.0

    def quote(self, con):
        p = self.cash_px if con == self.cash else self.fut_px
        return dict(ltp=p, open=p, high=p, low=p, prev_close=p)

    def execute(self, con, side, qty, why, must_fill=False):
        self.log_.append(("exec", con, side, qty, why))
        self.pos[con] = self.pos.get(con, 0) + (qty if side == "BUY" else -qty)
        return self.cash_px if con == self.cash else self.fut_px

    def expiry(self, con):
        from datetime import date as _d
        return _d(2099, 12, 31) if con == self.cash else date.today()


def cash_day(br):
    cfg = dict(tl.DEFAULT_CFG, symbol="BANKNIFTY", lots=1, cash_symbol="BANKBEES", risk_rs=5000, cash_max_rs=400000, long_only=True,
               confirm_entries=False, max_daily_loss_rs=0)
    idx = pd.bdate_range(end=date.today() - timedelta(days=1), periods=60)
    hist = pd.DataFrame(dict(Open=57000.0, High=57400.0, Low=56600.0, Close=57000.0), index=idx)
    st = tl.State(); st.lots = 1
    q = Q()
    d = tl.TradingDay(date.today(), hist, st, cfg, br, q, q)
    d.save = lambda: None
    return d, st, q


def test_cash_entry_sized_by_risk_and_stop_in_cash_terms():
    br = CashFake(); d, st, q = cash_day(br)
    d.enter(1, 57000.0, "Buy above prev top")
    assert br.log_[0][:4] == ("exec", "BANKBEES-EQ", "BUY", int(5000 / (570 * 0.02)))     # 438 shares: Rs 5,000 at the 2% max stop
    assert st.contract == "BANKBEES-EQ" and st.qty == 438 and st.entry == 57000.0
    trig = br.log_[-1][4]                                                                   # backstop priced in BANKBEES, not futures
    assert br.log_[-1][:2] == ("stop", "BANKBEES-EQ") and 560 < trig < 570
    assert d._since_entry == (57000.0, 57000.0)                                            # entry-day stop watched on the futures
    d.entered_today = True; d.open_px = 57000.0
    d.tick(dict(ltp=56990.0, high=57050.0, low=56950.0, open=57000.0))                     # small dip: no exit on a price-scale mix-up
    assert st.pos == 1


def test_cash_cap_and_no_roll():
    br = CashFake(); d, st, q = cash_day(br); d.cfg["cash_max_rs"] = 100000
    d.enter(1, 57000.0, "Buy")
    assert st.qty == int(100000 / 570)
    d.roll()
    assert not any(x[0] == "exec" and x[4].startswith("Roll") for x in br.log_)


def test_cash_exit_sells_only_the_bots_shares():
    br = CashFake(); d, st, q = cash_day(br)
    d.enter(1, 57000.0, "Buy"); br.pos["BANKBEES-EQ"] += 100                               # 100 more held outside the bot
    d.exit_position("System point", 56500.0)
    assert br.pos["BANKBEES-EQ"] == 100 and st.pos == 0


# ---- 5 Dec 2026: proxy bots (Bank Nifty signal -> SBIN futures), one at a time, margin room
class ProxyFake(LiveFake):
    proxy = "SBIN"

    def __init__(self):
        super().__init__(held=0); self.pos = {}; self.fut_px = 57000.0; self.sbi_px = 1140.0

    def reference_contract(self, today):
        return "BANKNIFTY26DECFUT"

    def proxy_contract(self, today):
        return "SBIN26DECFUT"

    def next_contract(self, con):
        return "SBIN27JANFUT" if con.startswith("SBIN") else "BANKNIFTY27JANFUT"

    def expiry(self, con):
        return date.today() + timedelta(days=10)

    def lot_size(self, con):
        return 750 if con.startswith("SBIN") else 30

    def quote(self, con):
        px = self.sbi_px if con.startswith("SBIN") else self.fut_px
        return dict(ltp=px, open=px, high=px, low=px, prev_close=px)

    def execute(self, con, side, qty, why, must_fill=False):
        self.log_.append(("exec", con, side, qty, why))
        self.pos[con] = self.pos.get(con, 0) + (qty if side == "BUY" else -qty)
        return self.sbi_px if con.startswith("SBIN") else self.fut_px


def proxy_day(br, tmp, name="bns", **kw):
    import json as _j
    room = os.path.join(tmp, "room.json"); _j.dump(dict(room=kw.pop("room", 500000), buf=0, at=__import__("time").time()), open(room, "w"))
    cfg = dict(tl.DEFAULT_CFG, symbol="BANKNIFTY", proxy_symbol="SBIN", lots=1, confirm_entries=False, max_daily_loss_rs=0,
               group_lock=os.path.join(tmp, "lock"), fo_room_file=room, margin_pct=25, **kw)
    idx = pd.bdate_range(end=date.today() - timedelta(days=1), periods=60)
    hist = pd.DataFrame(dict(Open=57000.0, High=57400.0, Low=56600.0, Close=57000.0), index=idx)
    st = tl.State(); st.lots = 1; q = Q(); sp = os.path.join(tmp, name + ".json")
    d = tl.TradingDay(date.today(), hist, st, cfg, br, q, q, state_path=sp)
    return d, st


def test_proxy_short_in_sbi_lot_stop_converted(tmp_path):
    br = ProxyFake(); d, st = proxy_day(br, str(tmp_path))
    d.enter(-1, 57000.0, "Sell below prev bottom")
    assert br.log_[0][:4] == ("exec", "SBIN26DECFUT", "SELL", 750) and st.qty == -750 and st.contract == "SBIN26DECFUT"
    stop = [x for x in br.log_ if x[0] == "stop"][-1]
    assert stop[1] == "SBIN26DECFUT" and stop[2] == "BUY" and 1140 < stop[4] < 1160          # BN 1% stop priced in SBIN terms
    assert d._since_entry == (57000.0, 57000.0)


def test_proxy_one_at_a_time_and_lock_freed(tmp_path):
    a = ProxyFake(); da, sa = proxy_day(a, str(tmp_path), "bns")
    b = ProxyFake(); db, sb = proxy_day(b, str(tmp_path), "bna")
    da.enter(1, 57000.0, "Buy")
    db.enter(1, 57000.0, "Buy")
    assert sa.pos == 1 and sb.pos == 0 and not any(x[0] == "exec" for x in b.log_)
    da.exit_position("System point", 56500.0)
    assert sa.pos == 0 and not os.path.exists(os.path.join(str(tmp_path), "lock"))
    db.done_for_day = False; db.enter(1, 57000.0, "Buy")
    assert sb.pos == 1


def test_proxy_needs_margin_room(tmp_path):
    br = ProxyFake(); d, st = proxy_day(br, str(tmp_path), room=100000)        # 750 x 1140 x 25% = Rs 2.14 L > 1 L
    d.enter(1, 57000.0, "Buy")
    assert st.pos == 0 and not any(x[0] == "exec" for x in br.log_)
    assert not os.path.exists(os.path.join(str(tmp_path), "lock"))


def test_proxy_rolls_in_own_family(tmp_path):
    br = ProxyFake(); d, st = proxy_day(br, str(tmp_path))
    d.enter(1, 57000.0, "Buy"); br.expiry = lambda con: date.today()
    d.roll()
    assert st.contract == "SBIN27JANFUT" and st.qty == 750


def test_close_mode_entry_day():
    """11 Dec 2026: crude's entry-day stop in 'close' mode - the exchange stop rests at the max stop on the entry day, an intraday dip
    through 1% does not exit, the check near the close does."""
    br = LiveFake(); d, st, q = day(br)
    d.cfg["entry_day_sl"] = "close"
    st.entry_date = str(date.today()); d.entered_today = True; st.entry = 63000.0
    assert abs(d.day_backstop() - 63000.0 * 0.98) < 1e-6
    d.cfg["entry_day_sl"] = "intraday"; assert abs(d.day_backstop() - 63000.0 * 0.99) < 1e-6
    d.cfg["entry_day_sl"] = "close"
    d.close_checked = False; d.before_close(dict(ltp=62200.0, open=63000.0, high=63100.0, low=62100.0))
    assert st.pos == 0 and any(x[0] == "exec" and "close" in x[4] for x in br.log_)


def test_crude_defaults_to_close_mode(tmp_path, monkeypatch):
    import json
    import run_bot
    p = tmp_path / "c.json"; p.write_text(json.dumps({"symbol": "CRUDEOILM", "exchange": "MCX", "session_close": "23:30"}))
    monkeypatch.setenv("TB_CONFIG", str(p)); assert run_bot.load_cfg()["entry_day_sl"] == "close"
    p.write_text(json.dumps({"symbol": "GOLDPETAL", "exchange": "MCX", "session_close": "23:30"})); assert run_bot.load_cfg()["entry_day_sl"] == "intraday"
    p.write_text(json.dumps({"symbol": "CRUDEOILM", "entry_day_sl": "intraday"})); assert run_bot.load_cfg()["entry_day_sl"] == "intraday"


def test_part_filled_entry_is_undone_or_halts():
    """19 Dec 2026 (audit): an entry that ends only part-filled is closed again (the bot really is flat); if that fails the bot halts
    and says how many shares / lots Angel holds without a stop."""
    import angel_broker as ab

    class Api:
        def __init__(s): s.sent = []; s.book = {}; s.fill_back = True
        def placeOrder(s, p):
            oid = f"O{len(s.sent) + 1}"; s.sent.append((p["transactiontype"], int(p["quantity"])))
            if len(s.sent) == 1:
                s.book[oid] = dict(orderid=oid, status="cancelled", averageprice="100", filledshares="15", text="part")     # entry: 15 of 30
            else:
                s.book[oid] = dict(orderid=oid, status="complete" if s.fill_back else "rejected", averageprice="99.5", filledshares=p["quantity"] if s.fill_back else "0", text="")
            return oid
        def orderBook(s): return dict(data=list(s.book.values()))
        def cancelOrder(s, oid, v): pass
        def modifyOrder(s, p): pass
    B = ab.AngelBroker.__new__(ab.AngelBroker); B.cfg = dict(slippage_pct=0.2); B.dry = False; B.log = lambda m: None; B.ex = "NFO"
    B.contracts = {"X": dict(token="1", tick=0.05)}; B.quote = lambda con: dict(ltp=100.0)
    _sl = ab.time.sleep; ab.time.sleep = lambda x: None
    try:
        B.api = Api()
        assert B.execute("X", "BUY", 30, "Buy above prev top") is None and B.api.sent == [("BUY", 30), ("SELL", 15)] and B.part_left == 0
        B.api = Api(); B.api.fill_back = False
        assert B.execute("X", "BUY", 30, "Buy above prev top", timeout_s=20) is None and B.part_left == 15
    finally:
        ab.time.sleep = _sl
    br = LiveFake(held=0); d, st, q = day(br, held=0)
    st.pos, st.qty, st.contract = 0, 0, None
    br.refuse_exec = True; br.part_left = 15
    d._lock_take = lambda: True; d._lock_free = lambda: None; d._margin_ok = lambda con, qty: None
    d.enter(1, 63500.0, "Buy above prev top")
    assert st.halted and st.pos == 0 and any("NO stop" in m for m in q.msgs)
