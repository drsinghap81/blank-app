"""Every bot's trades in one list, each with what its chart needs (4 Dec 2026, Amritpal: "in auto ... if some order is triggered I need
its chart with marking of when triggered, stopped and target hit as per bot strategy").

collect(...) -> list of dicts, newest first:
  id, bot, name, mk, side (BUY / SELL), state (open / closed / pending), live (True real orders / False paper / None),
  entry_t, exit_t (epoch seconds), entry, exit, stop (first stop), stop_now (current / last stop), target, why, pnl (Rs, or % with pnl_pct),
  chart = dict(src="angel", exch, token, iv)  |  dict(src="dcx", pair, res)  |  dict(src="stock", symbol)  |  None (no chart source)
Nothing here places or changes an order; it only reads the bots' own records."""
import json
import os
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def ts_of(v, daily_hm=(9, 15)):
    """epoch seconds from the bots' time formats (ISO with or without zone = IST, 'YYYY-MM-DD', '%d %b %H:%M' = IST, this year or last)."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v / 1000 if v > 1e11 else v)
    s = str(v).strip()
    try:
        if len(s) == 10 and s[4] == "-":
            d = date.fromisoformat(s)
            return int(datetime(d.year, d.month, d.day, *daily_hm, tzinfo=IST).timestamp())
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=IST)
        return int(d.timestamp())
    except Exception:  # noqa: BLE001
        pass
    now = datetime.now(IST)
    for fmt in ("%d %b %H:%M", "%d %b %Y %H:%M", "%d %b %H:%M:%S"):
        try:
            if "%Y" in fmt:
                d = datetime.strptime(s, fmt)
            else:
                d = datetime.strptime(f"{now.year} {s}", "%Y " + fmt)
                if d.replace(tzinfo=IST) > now + timedelta(days=1):
                    d = d.replace(year=now.year - 1)
            return int(d.replace(tzinfo=IST).timestamp())
        except Exception:  # noqa: BLE001
            continue
    return None


def _hm(day, hm):
    if not day or not hm:
        return None
    return ts_of(f"{day}T{hm}")


def _num(v):
    try:
        return round(float(v), 4) if v is not None and v != "" else None
    except Exception:  # noqa: BLE001
        return None


def stocks(J, mk="NSE"):
    out = []
    for sym, e in J.items():
        if sym.startswith("_") or not isinstance(e, dict):
            continue
        st = e.get("state") or "open"
        out.append(dict(id=f"stk:{sym}", bot=e.get("system") or "Stock buy", name=sym, mk=mk, side="BUY", state="pending" if st == "pending" else "open",
                        live=True, entry_t=ts_of(e.get("filled") or e.get("since")), entry=_num(e.get("entry")), exit_t=None, exit=None,
                        stop=_num(e.get("stop0") or e.get("stop")), stop_now=_num(e.get("stop")), target=_num(e.get("target")), why=None,
                        qty=e.get("qty"), chart=dict(src="stock", symbol=sym, mk=mk)))
    for k, e in list((J.get("_done") or {}).items())[-60:]:
        sym = k.split(":")[0]
        if e.get("state") == "cancelled" or not e.get("exit"):
            continue
        q = e.get("qty") or 0
        out.append(dict(id=f"stkd:{k}", bot=e.get("system") or "Stock buy", name=sym, mk=mk, side="BUY", state="closed", live=True,
                        entry_t=ts_of(e.get("filled") or e.get("since")), entry=_num(e.get("entry")), exit_t=ts_of(e.get("ended"), (15, 30)),
                        exit=_num(e.get("exit")), stop=_num(e.get("stop0") or e.get("stop")), stop_now=_num(e.get("stop")), target=_num(e.get("target")),
                        why=e.get("state"), qty=q, pnl=round((float(e["exit"]) - float(e.get("entry") or 0)) * q) if e.get("entry") else None,
                        chart=dict(src="stock", symbol=sym, mk=mk)))
    return out


def opt_trader(st, hist_path, days=30):
    out = []; seen = set()
    for t in st.get("trades", []):
        if t.get("state") == "cancelled":
            continue
        seen.add((st.get("day"), t.get("key"), t.get("signal")))
        out.append(_otr_row(t, st.get("day")))
    try:
        cut = (date.today() - timedelta(days=days)).isoformat()
        for line in open(hist_path):
            try:
                h = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if h.get("day", "") < cut or (h.get("day"), h.get("key"), h.get("signal")) in seen:
                continue
            out.append(_otr_row(dict(h, state="closed"), h.get("day")))
    except Exception:  # noqa: BLE001
        pass
    return out


def _otr_row(t, day):
    lot = t.get("lot") or 0
    return dict(id=f"otr:{day}:{t.get('key')}:{t.get('signal')}", bot="Option trader", name=f"{t.get('symbol')} {t.get('side')}" + (f" · {t['tsym']}" if t.get("tsym") else ""),
                mk="NFO", side="BUY", state=t.get("state"), live=bool(t.get("live_entry") is not None), paper_only=not t.get("live"),
                signal_t=ts_of(t.get("signal")), entry_t=ts_of(t.get("filled_at")), entry=_num(t.get("entry")), trigger=_num(t.get("trigger")),
                exit_t=ts_of(t.get("exit_at")), exit=_num(t.get("exit")), stop=_num(t.get("stop0") or t.get("stop")), stop_now=_num(t.get("stop")),
                target=_num(((t.get("half") or {}).get("px"))) if (t.get("half") or {}).get("px") else None, target_name="1R half booked",
                why=t.get("why"), pnl=t.get("pnl"), live_entry=t.get("live_entry"), live_exit=t.get("live_exit"),
                chart=dict(src="angel", exch="NFO", token=str(t["token"]), iv="FIVE_MINUTE") if t.get("token") else None)


def straddle(job, hist_path, name="NIFTY"):
    out = []; ex = "BFO" if name == "SENSEX" else "NFO"; lab = "Sensex" if name == "SENSEX" else "Nifty"
    st = job.st if job else {}
    days = []
    if st.get("legs"):
        days.append(dict(day=st["day"], at=st.get("at"), legs={k: dict(tsym=v["tsym"], token=v["token"]) for k, v in st["legs"].items()},
                         entry={k: v["entry"] for k, v in st["legs"].items()}, books={b: dict(legs=B) for b, B in st.get("books", {}).items()},
                         now={k: v.get("now") for k, v in st["legs"].items()}, live=st.get("live"), open=not st.get("done")))
    try:
        for line in open(hist_path):
            h = json.loads(line)
            if not st.get("legs") or h.get("day") != st.get("day"):
                days.append(h)
    except Exception:  # noqa: BLE001
        pass
    for h in days[-20:]:
        for typ in ("CE", "PE"):
            leg = (h.get("legs") or {}).get(typ) or {}
            e = (h.get("entry") or {}).get(typ)
            for b, B in (h.get("books") or {}).items():
                x = (B.get("legs") or {}).get(typ) or {}
                out.append(dict(id=f"strd:{name}:{h['day']}:{b}:{typ}", bot=f"Expiry straddle · {lab} ({'course' if b == 'course' else 'stop to entry'})",
                                name=f"{leg.get('tsym') or typ} (sold)", mk=ex, side="SELL", state="open" if x.get("exit") is None else "closed",
                                live=bool((h.get("live") or {}).get("on")) and (h.get("live") or {}).get("rule") == b, entry_t=_hm(h["day"], h.get("at") or "09:20"),
                                entry=_num(e), exit_t=_hm(h["day"], x.get("at")), exit=_num(x.get("exit")),
                                stop=_num(e * 1.3) if e else None, stop_now=_num(x.get("stop")), target=None, why=x.get("why"),
                                chart=dict(src="angel", exch=ex, token=str(leg["token"]), iv="FIVE_MINUTE") if leg.get("token") else None))
    return out


def turtle(st, token_of):
    out = []
    for nm, p in (st.get("pos") or {}).items():
        c = p.get("contract") or {}
        out.append(dict(id=f"tmcx:{nm}:{p.get('at')}", bot="Turtle MCX", name=f"{nm.replace('MCX:', '')} · {c.get('tsym')}", mk="MCX", side="BUY", state="open",
                        live=True, entry_t=ts_of(p.get("at")), entry=_num(p.get("entry")), exit_t=None, exit=None, stop=_num(p.get("fixed")),
                        stop_now=_num(p.get("stop")), target=None, why=None, chart=dict(src="angel", exch="MCX", token=str(c.get("token") or token_of("MCX", c.get("tsym")) or ""), iv="ONE_DAY")))
    for h in (st.get("hist") or [])[-30:]:
        tok = h.get("token") or token_of("MCX", h.get("tsym"))
        out.append(dict(id=f"tmcxh:{h.get('name')}:{h.get('at')}", bot="Turtle MCX", name=f"{str(h.get('name')).replace('MCX:', '')} · {h.get('tsym')}", mk="MCX", side="BUY",
                        state="closed", live=True, entry_t=ts_of(h.get("at")), entry=_num(h.get("entry")), exit_t=ts_of(h.get("out")), exit=_num(h.get("exit")),
                        stop=_num(h.get("fixed")), stop_now=_num(h.get("stop")), target=None, why=h.get("why"), pnl=h.get("pnl"),
                        chart=dict(src="angel", exch="MCX", token=str(tok), iv="ONE_DAY") if tok else None))
    return out


def top_bottom(inst, label, d, token_of):
    out = []
    try:
        S = json.load(open(os.path.join(d, "state.json")))
    except Exception:  # noqa: BLE001
        S = {}
    try:
        st = json.load(open(os.path.join(d, "status.json")))
    except Exception:  # noqa: BLE001
        st = {}
    for t in (S.get("trades") or [])[-30:]:
        if not t.get("Fill"):
            continue
        cn = t.get("Contract"); ex = "MCX" if inst in ("crude", "silver", "natgas", "gold") else "NFO"; tok = token_of(ex, cn) if cn else None
        side = str(t.get("Side") or "").upper(); side = "BUY" if side.startswith(("B", "L")) else "SELL"
        out.append(dict(id=f"tb:{inst}:{t.get('EntryDate')}:{cn}", bot=f"Top Bottom · {label}", name=str(cn or inst), mk=ex, side=side,
                        state="closed" if t.get("ExitDate") else "open", live=True, entry_t=ts_of(t.get("EntryDate")), entry=_num(t.get("Fill")),
                        exit_t=ts_of(t.get("ExitDate"), (15, 30)), exit=_num(t.get("ExitFill")),
                        stop=_num(t.get("Stop") or t.get("SL")), stop_now=_num(st.get("stop")) if not t.get("ExitDate") else None, target=None,
                        why=t.get("Reason"), pnl=t.get("PnL_fill"), chart=dict(src="angel", exch=ex, token=str(tok), iv="ONE_DAY") if tok else None))
    return out


def crypto_book(label, st, res, pair_of):
    out = []
    for coin, C in (st.get("coins") or {}).items():
        pair = pair_of(coin)
        for t in (C.get("trades") or [])[-30:]:
            out.append(dict(id=f"cx:{label}:{coin}:{t.get('entry_t')}", bot=label, name=coin, mk="CRYPTO", side=t.get("side"), state="closed", live=None,
                            entry_t=ts_of(t.get("ets") or t.get("entry_t")), entry=_num(t.get("entry")), exit_t=ts_of(t.get("xts") or t.get("exit_t")), exit=_num(t.get("exit")),
                            stop=_num(t.get("stop0") or t.get("stop")), stop_now=None, target=None, why=t.get("why"), pnl_pct=t.get("pct"),
                            chart=dict(src="dcx", pair=pair, res=res)))
        p = C.get("pos")
        if p:
            out.append(dict(id=f"cx:{label}:{coin}:{p.get('entry_t')}", bot=label, name=coin, mk="CRYPTO", side="BUY" if p.get("side", 1) > 0 else "SELL",
                            state="open", live=bool(((st.get("lpos") or {}).get(coin))), entry_t=ts_of(p.get("ets") or p.get("entry_t")), entry=_num(p.get("entry")),
                            exit_t=None, exit=None, stop=_num(p.get("stop0") or p.get("stop")), stop_now=_num(p.get("stop")), target=None, why=None,
                            chart=dict(src="dcx", pair=pair, res=res)))
    return out


def crypto_tb(st, pair_of):
    out = []
    for key, bk in (st.get("books") or {}).items():
        coin, nm = key.split(":")
        for t in (bk.get("trades") or [])[-20:]:
            out.append(dict(id=f"ctb:{key}:{t.get('entry_day')}", bot=f"Top Bottom crypto ({'buy+sell' if nm == 'both' else 'buy only'})", name=coin, mk="CRYPTO",
                            side=t.get("side"), state="closed", live=None, entry_t=ts_of(t.get("ts")) or ts_of(t.get("entry_day")), entry=_num(t.get("entry")),
                            exit_t=ts_of(t.get("exit_day")), exit=_num(t.get("exit")), stop=None, stop_now=None, target=None, why=t.get("why_out"),
                            pnl_pct=t.get("pct"), chart=dict(src="dcx", pair=pair_of(coin), res="1D")))
        if bk.get("pos") and bk.get("open_trade"):
            t = bk["open_trade"]
            out.append(dict(id=f"ctb:{key}:{t.get('entry_day')}", bot=f"Top Bottom crypto ({'buy+sell' if nm == 'both' else 'buy only'})", name=coin, mk="CRYPTO",
                            side=t.get("side"), state="open", live=None, entry_t=ts_of(t.get("ts")) or ts_of(t.get("entry_day")), entry=_num(t.get("entry")),
                            exit_t=None, exit=None, stop=None, stop_now=None, target=None, why=None, chart=dict(src="dcx", pair=pair_of(coin), res="1D")))
    return out
