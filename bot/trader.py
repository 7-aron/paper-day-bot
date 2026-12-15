"""One trading pass. GitHub Actions runs this every ~10 minutes in market hours.

Each pass is stateless: it reads everything it needs (clock, account, positions,
today's orders) from Alpaca, so a skipped or late run never leaves the bot
confused. Stops and targets live at the broker as bracket orders.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import MARKET_SYMBOL, SETTINGS, Settings
from .risk import (
    AccountState,
    daily_loss_limit_hit,
    daily_pnl_pct,
    entry_window_open,
    position_size,
    should_flatten,
    slots_available,
)
from .strategy import Signal, Skip, evaluate, market_bias, plan_order, session_open

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
ORDER_PREFIX = "orb"
DEAD_STATUSES = {"rejected", "canceled", "expired"}


class Journal:
    """Prints everything; writes only actions (orders, closes, halts, errors) to logs/DATE.jsonl."""

    def __init__(self, day: str):
        self.path = LOG_DIR / f"{day}.jsonl"

    def info(self, msg: str):
        print(msg, flush=True)

    def action(self, kind: str, **data):
        rec = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": kind, **data}
        print("ACTION", json.dumps(rec), flush=True)
        LOG_DIR.mkdir(exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(rec) + "\n")


def _val(x):
    return getattr(x, "value", x)


def entry_orders_today(orders):
    """Our bracket entry orders that actually went somewhere today."""
    out = []
    for o in orders:
        cid = o.client_order_id or ""
        if not cid.startswith(ORDER_PREFIX + "-"):
            continue
        if _val(o.status) in DEAD_STATUSES and float(o.filled_qty or 0) == 0:
            continue
        out.append(o)
    return out


def run(broker, s: Settings = SETTINGS, now_override=None) -> int:
    from .broker import NY

    clock = broker.clock()
    now = now_override or clock.timestamp.astimezone(NY)
    day = now.strftime("%Y-%m-%d")
    j = Journal(day)

    if not clock.is_open:
        j.info(f"{now:%Y-%m-%d %H:%M} ET: market closed, nothing to do.")
        return 0

    next_close = clock.next_close.astimezone(NY)
    acct = broker.account()
    positions = broker.positions()
    orders = broker.orders_since(session_open(now) - timedelta(hours=6))
    entries = entry_orders_today(orders)
    traded = {o.symbol for o in entries}

    state = AccountState(
        equity=float(acct.equity),
        last_equity=float(acct.last_equity),
        buying_power=float(acct.buying_power),
        open_positions=len(positions),
        trades_today=len(entries),
        traded_symbols_today=traded,
    )
    j.info(f"{now:%H:%M} ET | equity ${state.equity:,.2f} | day P&L {daily_pnl_pct(state):+.2%} | "
           f"positions {state.open_positions} | trades today {state.trades_today} | close at {next_close:%H:%M}")

    # 1. Daily loss limit: close everything and stand down for the day.
    if daily_loss_limit_hit(state, s):
        if positions or any(_val(o.status) in ("new", "accepted", "held", "partially_filled") for o in orders):
            broker.close_all()
            j.action("daily_loss_limit", equity=state.equity, day_pnl_pct=round(daily_pnl_pct(state), 4),
                     closed=[p.symbol for p in positions])
        else:
            j.info("Daily loss limit reached earlier; standing down.")
        return 0

    # 2. Flat by the close.
    if should_flatten(now, next_close, s):
        if positions:
            broker.close_all()
            j.action("flatten_before_close", closed=[p.symbol for p in positions])
        else:
            j.info("Near the close and already flat.")
        return 0

    # 3. Anything we hold that we didn't open today (e.g. a missed flatten) goes.
    for p in positions:
        if p.symbol not in traded:
            broker.close_position(p.symbol)
            j.action("close_leftover_position", symbol=p.symbol, qty=p.qty)
            state.open_positions -= 1

    # 4. New entries.
    if not entry_window_open(now, s):
        j.info(f"Entry window closed ({s.entry_window_end} ET); managing existing trades only.")
        return 0
    slots = slots_available(state, s)
    if slots <= 0:
        j.info("No free slots (position or daily trade cap).")
        return 0

    held = {p.symbol for p in positions}
    symbols = sorted(set(s.universe) | {MARKET_SYMBOL})
    bars = broker.intraday_bars(symbols, session_open(now), s.bar_minutes)
    bias = market_bias(bars.get(MARKET_SYMBOL), now, s)
    j.info(f"Market bias ({MARKET_SYMBOL} vs VWAP): {bias:+d}")

    signals = []
    for sym in s.universe:
        if sym in traded or sym in held:
            continue
        r = evaluate(sym, bars.get(sym), now, bias, s)
        if isinstance(r, Signal):
            signals.append(r)
            j.info(f"  SIGNAL {sym}: {r.side} — {r.reason}")
        else:
            j.info(f"  skip {sym}: {r.reason}")
    signals.sort(key=lambda x: x.score, reverse=True)

    placed = 0
    for sig in signals:
        if placed >= slots:
            break
        try:
            if sig.side == "sell":
                a = broker.asset(sig.symbol)
                if not (a.shortable and a.easy_to_borrow):
                    j.info(f"  skip {sig.symbol}: not easy to borrow for a short")
                    continue
            plan = plan_order(sig, broker.latest_price(sig.symbol), s)
            if isinstance(plan, Skip):
                j.info(f"  skip {sig.symbol}: {plan.reason}")
                continue
            qty = position_size(state.equity, state.buying_power, plan.entry_ref, plan.risk_per_share, s)
            if qty < 1:
                j.info(f"  skip {sig.symbol}: size rounds to zero shares")
                continue
            cid = f"{ORDER_PREFIX}-{day}-{sig.symbol}"   # one entry per symbol per day; Alpaca rejects duplicates
            o = broker.submit_bracket(sig.symbol, plan.side, qty, plan.take_profit, plan.stop_price, cid)
            placed += 1
            state.buying_power -= qty * plan.entry_ref
            j.action("enter", symbol=sig.symbol, side=plan.side, qty=qty, ref_price=plan.entry_ref,
                     stop=plan.stop_price, target=plan.take_profit,
                     risk_usd=round(qty * plan.risk_per_share, 2), why=sig.reason, order_id=str(o.id))
        except Exception as e:  # one bad order must not stop the others
            j.action("order_error", symbol=sig.symbol, error=str(e)[:300])
    if not signals:
        j.info("No setups this pass.")
    return 0


def session_loop(broker, max_minutes: float, every: int = 5, s: Settings = SETTINGS) -> int:
    """Stay up for the whole session: one pass right after each 5-minute bar
    closes, until the market closes (and we are flat) or max_minutes runs out.
    If started shortly before the open, wait for it."""
    import time as _t
    from .broker import NY

    deadline = _t.monotonic() + max_minutes * 60
    passes = 0
    while _t.monotonic() < deadline:
        try:
            clock = broker.clock()
            now = clock.timestamp.astimezone(NY)
            if not clock.is_open:
                wait = (clock.next_open - clock.timestamp).total_seconds()
                if passes == 0 and 0 < wait < 75 * 60 and _t.monotonic() + wait < deadline:
                    print(f"Market opens in {wait/60:.0f} min; waiting.", flush=True)
                    _t.sleep(wait + 5)
                    continue
                print("Market closed; session loop done.", flush=True)
                return 0
            run(broker, s)
            passes += 1
        except Exception as e:   # keep going; one bad pass must not end the day
            Journal(datetime.now(NY).strftime("%Y-%m-%d")).action("pass_error", error=str(e)[:300])
            now = datetime.now(NY)
        # sleep until 20s after the next bar boundary, so the bar we read has closed
        nxt = now.replace(second=0, microsecond=0) + timedelta(minutes=every - now.minute % every, seconds=20)
        _t.sleep(max(5.0, (nxt - now).total_seconds()))
    print("Time budget used up; handing over to a fresh run.", flush=True)
    return 3   # the workflow starts a follow-up run on this exit code


def main():
    import argparse
    from .broker import Broker

    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", action="store_true", help="run passes every 5 minutes until the close")
    ap.add_argument("--max-minutes", type=float, default=345)
    a = ap.parse_args()
    b = Broker()
    sys.exit(session_loop(b, a.max_minutes) if a.loop else run(b))


if __name__ == "__main__":
    main()
