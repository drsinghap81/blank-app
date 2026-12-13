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


def stocks(J, mk="NSE", auto_syms=()):
    """only what the automatic system bought (auto stock buys, auto baskets) and only once triggered - not hand-placed, adopted,
    My-pick or still-waiting GTT entries (4 Dec 2026, Amritpal: "I see some stock also in list those should not be there")."""
    out = []
    isauto = lambda sym, e: bool(e.get("auto")) or (sym in auto_syms and e.get("kind") not in ("MY_GTT", "ADOPT"))  # noqa: E731
    for sym, e in J.items():
        if sym.startswith("_") or not isinstance(e, dict) or not isauto(sym, e) or (e.get("state") or "open") == "pending":
            continue
        st = e.get("state") or "open"
        out.append(dict(id=f"stk:{sym}", bot=e.get("system") or "Stock buy", name=sym, mk=mk, side="BUY", state="pending" if st == "pending" else "open",
                        live=True, entry_t=ts_of(e.get("filled") or e.get("since")), entry=_num(e.get("entry")), exit_t=None, exit=None,
                        stop=_num(e.get("stop0") or e.get("stop")), stop_now=_num(e.get("stop")), target=_num(e.get("target")), why=None,
                        qty=e.get("qty"), chart=dict(src="stock", symbol=sym, mk=mk)))
    for k, e in list((J.get("_done") or {}).items()):
        sym = k.split(":")[0]
        if e.get("state") == "cancelled" or not e.get("exit") or not isauto(sym, e):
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
        if t.get("state") in ("cancelled", "pending"):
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
                why=t.get("why"), pnl=t.get("pnl"), live_entry=t.get("live_entry"), live_exit=t.get("live_exit"), ind="otr", qty=lot or None,
                chart=dict(src="angel", exch="NFO", token=str(t["token"]), iv="FIVE_MINUTE", und=str(t.get("symbol") or "")) if t.get("token") else None)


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
    for h in days:
        for typ in ("CE", "PE"):
            leg = (h.get("legs") or {}).get(typ) or {}
            e = (h.get("entry") or {}).get(typ)
            for b, B in (h.get("books") or {}).items():
                x = (B.get("legs") or {}).get(typ) or {}
                out.append(dict(id=f"strd:{name}:{h['day']}:{b}:{typ}", bot=f"Expiry straddle · {lab} ({'course' if b == 'course' else 'stop to entry'})",
                                name=f"{leg.get('tsym') or typ} (sold)", mk=ex, side="SELL", state="open" if x.get("exit") is None else "closed",
                                live=bool((h.get("live") or {}).get("on")) and (h.get("live") or {}).get("rule") == b, entry_t=_hm(h["day"], h.get("at") or "09:20"),
                                entry=_num(e), exit_t=_hm(h["day"], x.get("at")), exit=_num(x.get("exit")),
                                stop=_num(e * 1.3) if e else None, stop_now=_num(x.get("stop")), target=None, why=x.get("why"), qty=h.get("qty"),
                                pnl=round((e - x["exit"]) * (h.get("qty") or 0)) if e and x.get("exit") is not None else None,
                                chart=dict(src="angel", exch=ex, token=str(leg["token"]), iv="FIVE_MINUTE", und=name) if leg.get("token") else None))
    return out


def turtle(st, token_of):
    out = []
    for nm, p in (st.get("pos") or {}).items():
        c = p.get("contract") or {}
        out.append(dict(id=f"tmcx:{nm}:{p.get('at')}", bot="Turtle MCX", name=f"{nm.replace('MCX:', '')} · {c.get('tsym')}", mk="MCX", side="BUY", state="open",
                        live=True, entry_t=ts_of(p.get("at")), entry=_num(p.get("entry")), exit_t=None, exit=None, stop=_num(p.get("fixed")),
                        stop_now=_num(p.get("stop")), target=None, why=None, ind="turtle", tsym=c.get("tsym"), lots=p.get("lots"), mult=p.get("mult"),
                        chart=dict(src="angel", exch="MCX", token=str(c.get("token") or token_of("MCX", c.get("tsym")) or ""), iv="ONE_DAY")))
    for h in (st.get("hist") or []):
        tok = h.get("token") or token_of("MCX", h.get("tsym"))
        out.append(dict(id=f"tmcxh:{h.get('name')}:{h.get('at')}", bot="Turtle MCX", name=f"{str(h.get('name')).replace('MCX:', '')} · {h.get('tsym')}", mk="MCX", side="BUY",
                        state="closed", live=True, entry_t=ts_of(h.get("at")), entry=_num(h.get("entry")), exit_t=ts_of(h.get("out")), exit=_num(h.get("exit")),
                        stop=_num(h.get("fixed")), stop_now=_num(h.get("stop")), target=None, why=h.get("why"), pnl=h.get("pnl"), ind="turtle",
                        chart=dict(src="angel", exch="MCX", token=str(tok), iv="ONE_DAY") if tok else None))
    return out


TB_UND = {"bn": "BANKNIFTY", "nifty": "NIFTY", "bel": "BEL", "lt": "LT", "tmpv": "TMPV", "tcs": "TCS"}


def _tb_chart(inst, ex, tok):
    """5 Dec 2026: the contract's daily chart; an expired contract (no token any more) -> the index / stock it follows."""
    und = TB_UND.get(inst, "")
    if tok:
        return dict(src="angel", exch=ex, token=str(tok), iv="ONE_DAY", und=und)
    if und in IDX_TOK:
        return dict(src="angel", exch="NSE", token=IDX_TOK[und], iv="ONE_DAY")
    return dict(src="angel", exch="NSE", token="", iv="ONE_DAY", und=und) if und else None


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
    for t in (S.get("trades") or []):
        if not t.get("Fill"):
            continue
        cn = t.get("Contract"); ex = "MCX" if inst in ("crude", "silver", "natgas", "gold") else "NFO"; tok = token_of(ex, cn) if cn else None
        side = str(t.get("Side") or "").upper(); side = "BUY" if side.startswith(("B", "L")) else "SELL"
        out.append(dict(id=f"tb:{inst}:{t.get('EntryDate')}:{cn}", bot=f"Top Bottom · {label}", name=str(cn or inst), mk=ex, side=side,
                        state="closed" if t.get("ExitDate") else "open", live=True, entry_t=ts_of(t.get("EntryDate")), entry=_num(t.get("Fill")),
                        exit_t=ts_of(t.get("ExitDate"), (15, 30)), exit=_num(t.get("ExitFill")),
                        stop=_num(t.get("Stop") or t.get("SL")), stop_now=_num(st.get("stop")) if not t.get("ExitDate") else None, target=None,
                        why=t.get("Reason"), pnl=t.get("PnL_fill"), ind="tb", chart=_tb_chart(inst, ex, tok)))
    return out


def crypto_book(label, st, res, pair_of, ind=None):
    out = []
    for coin, C in (st.get("coins") or {}).items():
        pair = pair_of(coin)
        for t in (C.get("trades") or []):
            out.append(dict(id=f"cx:{label}:{coin}:{t.get('entry_t')}", bot=label, name=coin, mk="CRYPTO", side=t.get("side"), state="closed", live=None,
                            entry_t=ts_of(t.get("ets") or t.get("entry_t")), entry=_num(t.get("entry")), exit_t=ts_of(t.get("xts") or t.get("exit_t")), exit=_num(t.get("exit")),
                            stop=_num(t.get("stop0") or t.get("stop")), stop_now=_num(t.get("stop")), target=None, why=t.get("why"), pnl_pct=t.get("pct"),
                            ind=ind(coin) if callable(ind) else ind,
                            chart=dict(src="dcx", pair=pair, res=res)))
        p = C.get("pos")
        if p:
            out.append(dict(id=f"cx:{label}:{coin}:{p.get('entry_t')}", bot=label, name=coin, mk="CRYPTO", side="BUY" if p.get("side", 1) > 0 else "SELL",
                            state="open", live=bool(((st.get("lpos") or {}).get(coin))), entry_t=ts_of(p.get("ets") or p.get("entry_t")), entry=_num(p.get("entry")),
                            exit_t=None, exit=None, stop=_num(p.get("stop0") or p.get("stop")), stop_now=_num(p.get("stop")), target=None, why=None,
                            ind=ind(coin) if callable(ind) else ind, chart=dict(src="dcx", pair=pair, res=res)))
    return out


def crypto_tb(st, pair_of):
    out = []
    for key, bk in (st.get("books") or {}).items():
        coin, nm = key.split(":")
        for t in (bk.get("trades") or []):
            out.append(dict(id=f"ctb:{key}:{t.get('entry_day')}", bot=f"Top Bottom crypto ({'buy+sell' if nm == 'both' else 'buy only'})", name=coin, mk="CRYPTO",
                            side=t.get("side"), state="closed", live=None, entry_t=ts_of(t.get("ts")) or ts_of(t.get("entry_day")), entry=_num(t.get("entry")),
                            exit_t=ts_of(t.get("exit_day")), exit=_num(t.get("exit")), stop=None, stop_now=None, target=None, why=t.get("why_out"),
                            pnl_pct=t.get("pct"), ind="tb", chart=dict(src="dcx", pair=pair_of(coin), res="1D")))
        if bk.get("pos") and bk.get("open_trade"):
            t = bk["open_trade"]
            out.append(dict(id=f"ctb:{key}:{t.get('entry_day')}", bot=f"Top Bottom crypto ({'buy+sell' if nm == 'both' else 'buy only'})", name=coin, mk="CRYPTO",
                            side=t.get("side"), state="open", live=None, entry_t=ts_of(t.get("ts")) or ts_of(t.get("entry_day")), entry=_num(t.get("entry")),
                            exit_t=None, exit=None, stop=None, stop_now=None, target=None, why=None, ind="tb", chart=dict(src="dcx", pair=pair_of(coin), res="1D")))
    return out


def crypto_sq(st):
    """5 Dec 2026: ETH 5-minute squeeze bot (crypto_sq.py), both paper books; the live-mirrored book's trades say live=True when CoinDCX
    held the position. signal_t = the setup candle (marked 'Signal' on the chart); R and Rs P&L are the paper book's (0.15% cost)."""
    out = []; main = (((st.get("live") or {}).get("ETH")) or {}).get("book", "2%")
    for k, D in (st.get("books") or {}).items():
        lab = "ETH squeeze (15-min quiet hours)" if k == "15m Q" else f"ETH squeeze ({k} exit)"
        rows = [(t, "closed") for t in (D.get("trades") or [])] + ([(D["pos"], "open")] if D.get("pos") else [])
        for t, state in rows:
            side = t.get("side")
            side = ("BUY" if side > 0 else "SELL") if isinstance(side, (int, float)) else side
            lv = t.get("live")
            out.append(dict(id=f"sq:{k}:{t.get('ets')}", bot=lab, name="ETH", mk="CRYPTO", side=side, state=state,
                            live=True if lv else (False if k != main or state == "closed" else None),
                            signal_t=t.get("sbar"), entry_t=t.get("ets"), entry=_num(t.get("entry")), exit_t=t.get("xts"), exit=_num(t.get("exit")),
                            stop=_num(t.get("stop")), stop_now=_num(t.get("stop")), target=None, why=t.get("why"),
                            pnl=t.get("pnl"), pnl_pct=t.get("pct"), R=t.get("R"), notional=t.get("notional"), ind="sq",
                            chart=dict(src="dcx", pair="B-ETH_USDT", res="15" if k == "15m Q" else "5")))
    return out


IDX_TOK = {"NIFTY": "99926000", "BANKNIFTY": "99926009"}


def condor(job):
    """5 Dec 2026: iron condors / Nifty put spread (condor_bot.py). Chart = the index (daily) with the strikes drawn as levels; P&L in Rs
    (paper after costs; the live P&L before charges when it went to Angel). No entry / exit price on the index - the trade is a credit."""
    out = []; H = []
    try:
        for line in open(job.hp):
            try:
                H.append(json.loads(line))
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    rows = [(h, "closed") for h in H] + [(p, "open") for p in (job.st.get("pos") or []) if p.get("status") == "open"]
    for h, state in rows:
        strikes = h.get("strikes") or {k: L.get("k") for k, L in (h.get("legs") or {}).items()}
        idx = (h.get("name") or "NIFTY").upper(); lab = h.get("label") or f"{idx.title()} condor"
        nm = {"LP": "long put", "SP": "short put", "SC": "short call", "LC": "long call"}
        lv = [dict(p=_num(v), name=nm.get(k, k), color="#D64545" if k.startswith("S") else "#94A3B8") for k, v in strikes.items() if v is not None]
        live = h.get("live_pnl") is not None if state == "closed" else bool((h.get("live") or {}).get("on"))
        out.append(dict(id=f"cd:{h.get('id')}:{h.get('opened')}", bot=lab, name=f"{lab} {h.get('expiry')}", mk="NFO", side="SELL", state=state, live=live,
                        entry_t=ts_of(h.get("opened")), entry=None, exit_t=ts_of(h.get("exit_at")) if state == "closed" else None, exit=None,
                        stop=None, stop_now=None, target=None, why=h.get("closing"), credit=h.get("credit"), qty=h.get("qty"),
                        pnl=h.get("live_pnl") if h.get("live_pnl") is not None else h.get("pnl"), paper_pnl=h.get("pnl"), levels=lv,
                        chart=dict(src="angel", exch="NSE", token=IDX_TOK.get(idx, "99926000"), iv="ONE_DAY")))
    return out


def moomoo(st):
    """5 Dec 2026: moomoo Top Bottom ETF bot (mm_tb.py), US and ASX. Daily chart of the ETF from the app's own files."""
    out = []; MKN = {"US": "US", "AU": "ASX"}
    for t in st.get("trades") or []:
        out.append(dict(id=f"mm:{t.get('mk')}:{t.get('sym')}:{t.get('entry_date')}", bot=f"Top Bottom moomoo · {MKN.get(t.get('mk'), t.get('mk'))}", name=t.get("sym"),
                        mk=MKN.get(t.get("mk"), "US"), side="BUY", state="closed", live=True, entry_t=ts_of(t.get("entry_date")), entry=_num(t.get("entry")),
                        exit_t=ts_of(t.get("exit_date")), exit=_num(t.get("exit")), stop=None, stop_now=None, target=None, why=t.get("why"),
                        qty=t.get("qty"), pnl_pct=t.get("pct"), pnl_ccy=t.get("pnl"), chart=dict(src="stock", symbol=t.get("sym"), mk=MKN.get(t.get("mk"), "US"))))
    for mk, P in (st.get("pos") or {}).items():
        for sym, p in (P or {}).items():
            if not p.get("entry"):
                continue
            out.append(dict(id=f"mm:{mk}:{sym}:{p.get('entry_date')}", bot=f"Top Bottom moomoo · {MKN.get(mk, mk)}", name=sym, mk=MKN.get(mk, "US"), side="BUY",
                            state="open", live=True, entry_t=ts_of(p.get("entry_date")), entry=_num(p.get("entry")), exit_t=None, exit=None,
                            stop=_num(p.get("stop0") or p.get("stop")), stop_now=_num(p.get("stop")), target=None, why=None, qty=p.get("qty"),
                            chart=dict(src="stock", symbol=sym, mk=MKN.get(mk, "US"))))
    return out


# ---------------------------------------------------------------- the bots' own indicators on a trade's chart (4 Dec 2026, Amritpal:
# "charts I need with actual indicators marked"). bars = [[epoch, o, h, l, c, (vol)]] oldest first -> dict(lines=[...], pane=...).
def indicators(kind, bars):
    if not bars or not kind:
        return None
    t = [b[0] for b in bars]; h = [b[2] for b in bars]; l = [b[3] for b in bars]; c = [b[4] for b in bars]; n = len(c)
    R = lambda v: [None if x is None else round(float(x), 4) for x in v]  # noqa: E731
    if kind == "otr":                                    # option trader: RSI(14) > 60 cross, close above BB upper (20, 2), above VWAP; 5 EMA exit
        import opt_trader as O
        vw = []; pv = vv = 0.0; d0 = None
        for i, b in enumerate(bars):
            d = datetime.fromtimestamp(b[0], IST).date()
            if d != d0:
                pv = vv = 0.0; d0 = d
            v = b[5] if len(b) > 5 and b[5] else 0.0
            pv += (b[2] + b[3] + b[4]) / 3 * v; vv += v
            vw.append(pv / vv if vv else None)
        return dict(lines=[dict(name="BB upper (20, 2)", color="#8B5CF6", v=R(O.bb_upper(c))), dict(name="VWAP", color="#0EA5E9", v=R(vw)),
                           dict(name="5 EMA (exit)", color="#F59E0B", v=R(O.ema(c, 5)))],
                    pane=dict(name="RSI 14", v=R(O.rsi(c)), levels=[60]))
    if kind == "turtle":                                 # Turtle 20/10: buy above the 20-day high, exit under the 10-day low
        hi20 = [max(h[i - 20:i]) if i >= 20 else None for i in range(n)]; lo10 = [min(l[i - 10:i]) if i >= 10 else None for i in range(n)]
        return dict(lines=[dict(name="20-day high (entry)", color="#0E9F6E", v=R(hi20)), dict(name="10-day low (exit)", color="#D64545", v=R(lo10))])
    if kind == "tb":                                     # Top Bottom: last top / bottom of the daily close (every 1-day turn)
        import sys
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import numpy as np
        from topbottom_backtest import confirmed_swings
        T, B, _ = confirmed_swings(np.asarray(c, float), 0.0)
        f = lambda a: [None if x != x else float(x) for x in a]  # noqa: E731
        return dict(lines=[dict(name="Last top (buy above)", color="#0E9F6E", v=R(f(T))), dict(name="Last bottom (sell below)", color="#D64545", v=R(f(B)))])
    if kind in ("kalman", "kalman_trend"):               # Kalman Breakout Bands: close beyond the band; BTC 4-hour trades with the 200 SMA slope
        import crypto_kb as K
        _, up, lo, _ = K.bands(h, l, c)
        L = [dict(name="Kalman upper band", color="#0E9F6E", v=R(up)), dict(name="Kalman lower band", color="#D64545", v=R(lo)), dict(name="Kalman line", color="#7C8CFF", v=R(K.kalman(c)))]
        if kind == "kalman_trend":
            L.append(dict(name="200-bar SMA (trend gate)", color="#94A3B8", v=R(K.trend(c)[2])))
        return dict(lines=L)
    if kind == "sq":                                     # ETH squeeze: 20 / 200 SMA, Bollinger (20, 2); lower panel = 20/200 gap % (exit at 2 / 6)
        sma = lambda n: [sum(c[i - n + 1:i + 1]) / n if i >= n - 1 else None for i in range(n_)]  # noqa: E731
        n_ = n; s20 = sma(20); s200 = sma(200); up = []; lo = []
        for i in range(n):
            if i >= 19:
                w = c[i - 19:i + 1]; m = s20[i]; sd = (sum((x - m) ** 2 for x in w) / 19) ** 0.5
                up.append(m + 2 * sd); lo.append(m - 2 * sd)
            else:
                up.append(None); lo.append(None)
        gap = [None if s20[i] is None or s200[i] is None else abs(s20[i] / s200[i] - 1) * 100 for i in range(n)]
        return dict(lines=[dict(name="20 SMA (BB middle)", color="#2563EB", v=R(s20)), dict(name="200 SMA", color="#E08A00", v=R(s200)),
                           dict(name="BB upper (20, 2)", color="#A78BFA", v=R(up)), dict(name="BB lower (20, 2)", color="#A78BFA", v=R(lo))],
                    pane=dict(name="20/200 gap %", v=R(gap), levels=[2, 6]))
    if kind == "ut":                                     # UT Bot: ATR trailing stop (key 4.5, ATR 7) - signal when the close crosses it
        import crypto_ut as U
        return dict(lines=[dict(name="UT Bot trail (4.5 x ATR 7)", color="#F59E0B", v=R(U.ut(h, l, c)[1]))])
    return None
