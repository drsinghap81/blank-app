"""11 Dec 2026 (Amritpal: "Yes do a pilot" - after the live journal showed Top Bottom at 14 live trades, 2 won, about -Rs 53k, mostly
entry-day stops / daily loss limit as price broke a level and reversed). The crypto test (top-bottom-crypto-wick-vs-close-test) found a
2% minimum turn depth fixed most of the whipsaw. Here: the LIVE sleeves only (Bank Nifty both sides, L&T and BEL buy-only signals,
MCX crude both, silver / natgas buy > 200-day, gold buy), min turn 0 / 0.5 / 1 / 2 / 3%, with the entry-day stop
  (a) live all day on the daily range - pessimistic (the day's low is assumed to come after the entry), and
  (b) checked on the close, exit at the close.
No Indian intraday history long enough for the exact order, so the truth for the live bots (stop live all day) lies between (a) and (b)."""
import os
import sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
os.environ["SWINGS"] = "0,0.5,1,2,3"
os.environ["SLEEVES"] = "BANKNIFTY,LT,BEL,MCX CRUDE,MCX SILVER,MCX NATGAS,MCX GOLD" if not os.environ.get("PILOT") else "BANKNIFTY,MCX CRUDE,MCX GOLD"
import tb_min_swing  # noqa: E402
for fill in ("intraday", "close"):
    os.environ["FILL"] = fill
    print(f"R| ######## entry-day stop: {'live all day (pessimistic)' if fill == 'intraday' else 'checked on the close, exit at the close'}", flush=True)
    tb_min_swing.main()
