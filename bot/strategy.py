"""Opening-range breakout strategy. Pure functions only: no network, no broker.

The idea, in plain words:
  1. The first 15 minutes of the US session (9:30-9:45 New York time) set a
     high and a low: the "opening range".
  2. If a stock later closes a 5-minute bar above that high, on above-average
     volume, above its VWAP, and the overall market (SPY) is also leaning up,
     buy it. The mirror image (below the low, market leaning down) is a short.
  3. The stop-loss sits at the middle of the opening range. The take-profit
     sits at twice the stop distance. Both are placed with the broker at the
     same moment as the entry (a "bracket" order), so they work even if the
     bot itself is not running.
  4. Don't chase: if price has already run more than half a range past the
     breakout level, skip it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Optional

import pandas as pd

from .config import Settings

NY_OPEN = time(9, 30)


@dataclass
class Signal:
    symbol: str
    side: str                 # "buy" (long) or "sell" (short)
    ref_price: float          # close of the breakout bar
    stop_price: float
    range_high: float
    range_low: float
    relative_volume: float
    reason: str

    @property
    def score(self) -> float:
        return self.relative_volume


@dataclass
class Skip:
    symbol: str
    reason: str


@dataclass
class OrderPlan:
    symbol: str
    side: str
    entry_ref: float
    stop_price: float
    take_profit: float

    @property
    def risk_per_share(self) -> float:
        return abs(self.entry_ref - self.stop_price)


def session_open(now: datetime) -> datetime:
    return now.replace(hour=NY_OPEN.hour, minute=NY_OPEN.minute, second=0, microsecond=0)


def completed_session_bars(bars: pd.DataFrame, now: datetime, bar_minutes: int) -> pd.DataFrame:
    """Bars that started at/after 9:30 today and have fully closed by `now`.
    `bars` is indexed by bar START time (tz-aware, New York)."""
    if bars is None or bars.empty:
        return bars
    start = session_open(now)
    done = bars.index + timedelta(minutes=bar_minutes) <= now
    return bars[(bars.index >= start) & done]


def vwap(bars: pd.DataFrame) -> float:
    typical = (bars["high"] + bars["low"] + bars["close"]) / 3.0
    vol = bars["volume"].astype(float)
    if vol.sum() <= 0:
        return float(bars["close"].iloc[-1])
    return float((typical * vol).sum() / vol.sum())


def market_bias(bars: pd.DataFrame, now: datetime, s: Settings) -> int:
    """+1 if the market ETF is above its VWAP, -1 if below, 0 if unknown."""
    b = completed_session_bars(bars, now, s.bar_minutes)
    if b is None or b.empty:
        return 0
    last = float(b["close"].iloc[-1])
    v = vwap(b)
    if last > v:
        return 1
    if last < v:
        return -1
    return 0


def evaluate(symbol: str, bars: pd.DataFrame, now: datetime, bias: int, s: Settings):
    """Return a Signal if `symbol` is breaking out right now, else a Skip with the reason."""
    b = completed_session_bars(bars, now, s.bar_minutes)
    if b is None or b.empty:
        return Skip(symbol, "no bars yet")

    or_end = session_open(now) + timedelta(minutes=s.opening_range_minutes)
    if now < or_end:
        return Skip(symbol, "opening range still forming")

    or_bars = b[b.index < or_end]
    after = b[b.index >= or_end]
    expected = s.opening_range_minutes // s.bar_minutes
    if len(or_bars) < max(2, expected - 1):
        return Skip(symbol, f"incomplete opening range ({len(or_bars)} bars)")
    if after.empty:
        return Skip(symbol, "no bar closed since opening range")

    hi = float(or_bars["high"].max())
    lo = float(or_bars["low"].min())
    rng = hi - lo
    last = after.iloc[-1]
    close = float(last["close"])

    if close < s.min_price:
        return Skip(symbol, f"price {close:.2f} below minimum")
    if rng <= 0:
        return Skip(symbol, "zero-width range")
    rng_pct = rng / close
    if rng_pct < s.min_range_pct:
        return Skip(symbol, f"range {rng_pct:.2%} too tight")
    if rng_pct > s.max_range_pct:
        return Skip(symbol, f"range {rng_pct:.2%} too wide")

    prior = b.iloc[:-1]["volume"].astype(float)
    avg_vol = float(prior.mean()) if len(prior) else 0.0
    rel_vol = float(last["volume"]) / avg_vol if avg_vol > 0 else 0.0
    v = vwap(b)
    mid = (hi + lo) / 2.0

    if close > hi:
        if close > hi + s.max_extension * rng:
            return Skip(symbol, "breakout already extended, not chasing")
        if close <= v:
            return Skip(symbol, "above range but below VWAP")
        if bias < 0:
            return Skip(symbol, "long setup but market leaning down")
        if rel_vol < s.min_relative_volume:
            return Skip(symbol, f"weak volume ({rel_vol:.2f}x)")
        return Signal(symbol, "buy", close, round(mid, 2), hi, lo, rel_vol,
                      f"closed {close:.2f} above opening high {hi:.2f} on {rel_vol:.1f}x volume")

    if close < lo:
        if not s.allow_shorts:
            return Skip(symbol, "shorts disabled")
        if close < lo - s.max_extension * rng:
            return Skip(symbol, "breakdown already extended, not chasing")
        if close >= v:
            return Skip(symbol, "below range but above VWAP")
        if bias > 0:
            return Skip(symbol, "short setup but market leaning up")
        if rel_vol < s.min_relative_volume:
            return Skip(symbol, f"weak volume ({rel_vol:.2f}x)")
        return Signal(symbol, "sell", close, round(mid, 2), hi, lo, rel_vol,
                      f"closed {close:.2f} below opening low {lo:.2f} on {rel_vol:.1f}x volume")

    return Skip(symbol, "inside opening range")


def plan_order(sig: Signal, live_price: Optional[float], s: Settings):
    """Re-anchor the signal to the live price just before sending the order.
    Returns an OrderPlan, or a Skip if the live price makes the trade invalid."""
    p = float(live_price) if live_price else sig.ref_price
    rng = sig.range_high - sig.range_low
    if sig.side == "buy":
        if p > sig.range_high + s.max_extension * rng:
            return Skip(sig.symbol, f"live price {p:.2f} ran too far, not chasing")
        if p - sig.stop_price < 0.02:
            return Skip(sig.symbol, f"live price {p:.2f} already at the stop")
        tp = p + s.reward_to_risk * (p - sig.stop_price)
    else:
        if p < sig.range_low - s.max_extension * rng:
            return Skip(sig.symbol, f"live price {p:.2f} ran too far, not chasing")
        if sig.stop_price - p < 0.02:
            return Skip(sig.symbol, f"live price {p:.2f} already at the stop")
        tp = p - s.reward_to_risk * (sig.stop_price - p)
    return OrderPlan(sig.symbol, sig.side, round(p, 2), round(sig.stop_price, 2), round(tp, 2))
