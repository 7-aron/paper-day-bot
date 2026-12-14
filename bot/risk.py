"""Risk controls. Pure functions: every rule here is unit-tested."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from .config import Settings


@dataclass
class AccountState:
    equity: float
    last_equity: float          # equity at yesterday's close
    buying_power: float
    open_positions: int
    trades_today: int
    traded_symbols_today: set


def daily_pnl_pct(a: AccountState) -> float:
    if a.last_equity <= 0:
        return 0.0
    return (a.equity - a.last_equity) / a.last_equity


def daily_loss_limit_hit(a: AccountState, s: Settings) -> bool:
    return daily_pnl_pct(a) <= -s.daily_loss_limit_pct


def should_flatten(now: datetime, next_close: datetime, s: Settings) -> bool:
    return now >= next_close - timedelta(minutes=s.flatten_minutes_before_close)


def entry_window_open(now: datetime, s: Settings) -> bool:
    hh, mm = (int(x) for x in s.entry_window_end.split(":"))
    return now.time() < now.replace(hour=hh, minute=mm).time()


def slots_available(a: AccountState, s: Settings) -> int:
    by_positions = s.max_open_positions - a.open_positions
    by_trades = s.max_trades_per_day - a.trades_today
    return max(0, min(by_positions, by_trades))


def position_size(equity: float, buying_power: float, price: float, risk_per_share: float, s: Settings) -> int:
    """Whole shares such that (a) a stop-out loses at most risk_per_trade_pct of
    equity, (b) the position is at most max_position_pct of equity, and (c) it
    fits in buying power. Bracket orders need whole shares."""
    if price <= 0 or risk_per_share <= 0:
        return 0
    by_risk = (equity * s.risk_per_trade_pct) / risk_per_share
    by_cap = (equity * s.max_position_pct) / price
    by_bp = (buying_power * 0.95) / price
    return max(0, math.floor(min(by_risk, by_cap, by_bp)))
