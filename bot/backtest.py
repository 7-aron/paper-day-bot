"""Replay the exact strategy and risk rules over past days of 5-minute bars.

    python -m bot.backtest --days 120

Uses Alpaca's free IEX data, so it needs the same API keys as the bot.
Assumptions (deliberately a bit pessimistic):
  * a signal on a bar that closes at t is filled at the NEXT bar's open,
    plus 0.02% slippage on every fill;
  * if a bar touches both the stop and the target, the stop counts;
  * stop-loss fills at the stop price (gaps through the stop fill at the open);
  * everything still open is sold 20 minutes before the close.
Real fills will differ; IEX volume is a slice of total volume.
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

import pandas as pd

from .config import MARKET_SYMBOL, SETTINGS, Settings
from .risk import position_size
from .strategy import Signal, evaluate, market_bias, plan_order

SLIP = 0.0002


@dataclass
class Pos:
    symbol: str
    side: str
    qty: int
    entry: float
    stop: float
    target: float


def simulate_day(day_bars: dict, s: Settings, equity: float):
    """day_bars: symbol -> 5-min bars for one session (NY tz index). Returns (pnl, trades)."""
    spy = day_bars.get(MARKET_SYMBOL)
    if spy is None or spy.empty:
        return 0.0, []
    times = sorted(set().union(*[set(b.index) for b in day_bars.values() if b is not None]))
    if not times:
        return 0.0, []
    day0 = times[0].replace(hour=9, minute=30)
    close_t = day0.replace(hour=16, minute=0)
    flat_t = close_t - timedelta(minutes=s.flatten_minutes_before_close)
    hh, mm = map(int, s.entry_window_end.split(":"))
    entry_end = day0.replace(hour=hh, minute=mm)

    open_pos: list[Pos] = []
    pending: list = []
    trades, traded, realized, halted = [], set(), 0.0, False

    def close(p, px, why):
        nonlocal realized
        px = px * (1 - SLIP) if p.side == "buy" else px * (1 + SLIP)
        pnl = (px - p.entry) * p.qty * (1 if p.side == "buy" else -1)
        realized += pnl
        trades.append({"symbol": p.symbol, "side": p.side, "qty": p.qty, "entry": round(p.entry, 2),
                       "exit": round(px, 2), "pnl": round(pnl, 2), "why": why})

    for t in times:
        now = t + timedelta(minutes=s.bar_minutes)     # moment this bar closes
        # 1) fill entries decided on the previous bar at this bar's open
        for sig in pending:
            b = day_bars[sig.symbol]
            if t not in b.index:
                continue
            o = float(b.loc[t, "open"])
            plan = plan_order(sig, o, s)
            if not hasattr(plan, "take_profit"):
                continue
            qty = position_size(equity + realized, 4 * (equity + realized), plan.entry_ref, plan.risk_per_share, s)
            if qty < 1:
                continue
            fill = o * (1 + SLIP) if sig.side == "buy" else o * (1 - SLIP)
            open_pos.append(Pos(sig.symbol, sig.side, qty, fill, plan.stop_price, plan.take_profit))
            traded.add(sig.symbol)
        pending = []

        # 2) stops / targets within this bar
        for p in list(open_pos):
            b = day_bars[p.symbol]
            if t not in b.index:
                continue
            bar = b.loc[t]
            o, h, l = float(bar["open"]), float(bar["high"]), float(bar["low"])
            if p.side == "buy":
                if l <= p.stop:
                    close(p, min(o, p.stop), "stop"); open_pos.remove(p)
                elif h >= p.target:
                    close(p, max(o, p.target), "target"); open_pos.remove(p)
            else:
                if h >= p.stop:
                    close(p, max(o, p.stop), "stop"); open_pos.remove(p)
                elif l <= p.target:
                    close(p, min(o, p.target), "target"); open_pos.remove(p)

        # 3) mark to market for daily loss limit
        mtm = realized
        for p in open_pos:
            b = day_bars[p.symbol]
            if t in b.index:
                c = float(b.loc[t, "close"])
                mtm += (c - p.entry) * p.qty * (1 if p.side == "buy" else -1)
        if not halted and mtm <= -s.daily_loss_limit_pct * equity:
            halted = True
            for p in list(open_pos):
                close(p, float(day_bars[p.symbol].loc[:t, "close"].iloc[-1]), "loss limit"); open_pos.remove(p)

        # 4) flatten near the close
        if now >= flat_t:
            for p in list(open_pos):
                close(p, float(day_bars[p.symbol].loc[:t, "close"].iloc[-1]), "end of day"); open_pos.remove(p)
            break

        # 5) new signals
        if halted or now >= entry_end:
            continue
        slots = min(s.max_open_positions - len(open_pos), s.max_trades_per_day - len(traded))
        if slots <= 0:
            continue
        bias = market_bias(spy.loc[:t], now, s)
        sigs = []
        for sym in s.universe:
            if sym in traded or any(p.symbol == sym for p in open_pos) or sym not in day_bars:
                continue
            r = evaluate(sym, day_bars[sym].loc[:t], now, bias, s)
            if isinstance(r, Signal):
                sigs.append(r)
        sigs.sort(key=lambda x: x.score, reverse=True)
        pending = sigs[:slots]

    return realized, trades


def summarize(daily: pd.DataFrame, trades: pd.DataFrame, start_equity: float) -> str:
    eq = start_equity + daily["pnl"].cumsum()
    peak = eq.cummax()
    dd = ((eq - peak) / peak).min() if len(eq) else 0.0
    rets = daily["pnl"] / start_equity
    sharpe = (rets.mean() / rets.std() * math.sqrt(252)) if rets.std() > 0 else 0.0
    wins = trades[trades.pnl > 0] if len(trades) else trades
    losses = trades[trades.pnl < 0] if len(trades) else trades
    pf = (wins.pnl.sum() / -losses.pnl.sum()) if len(losses) and losses.pnl.sum() < 0 else float("nan")
    lines = [
        f"Days: {len(daily)} ({daily['date'].iloc[0]} to {daily['date'].iloc[-1]})" if len(daily) else "Days: 0",
        f"Total P&L: ${daily['pnl'].sum():,.2f} ({daily['pnl'].sum()/start_equity:+.2%}) on ${start_equity:,.0f}",
        f"Trades: {len(trades)} | win rate: {len(wins)/len(trades):.0%}" if len(trades) else "Trades: 0",
        f"Avg win ${wins.pnl.mean():,.2f} | avg loss ${losses.pnl.mean():,.2f} | profit factor {pf:.2f}"
        if len(wins) and len(losses) else "",
        f"Winning days: {(daily.pnl > 0).mean():.0%} | best day ${daily.pnl.max():,.2f} | worst day ${daily.pnl.min():,.2f}",
        f"Max drawdown: {dd:.2%} | Sharpe (daily, annualised): {sharpe:.2f}",
    ]
    if len(trades):
        lines.append("Exits: " + ", ".join(f"{k} {v}" for k, v in trades["why"].value_counts().items()))
    return "\n".join(l for l in lines if l)


def run(days: int, s: Settings = SETTINGS, equity: float = 100_000.0, dump=None):
    from alpaca.trading.requests import GetCalendarRequest

    from .broker import NY, Broker

    b = Broker()
    end = datetime.now(NY).date() - timedelta(days=1)
    cal = b.trading.get_calendar(GetCalendarRequest(start=end - timedelta(days=int(days * 1.6) + 10), end=end))
    cal = cal[-days:]
    symbols = sorted(set(s.universe) | {MARKET_SYMBOL})
    daily, all_trades = [], []
    # fetch in ~20-day chunks to keep requests modest
    for i in range(0, len(cal), 20):
        chunk = cal[i:i + 20]
        start = datetime.combine(chunk[0].date, datetime.min.time(), NY)
        stop = datetime.combine(chunk[-1].date, datetime.max.time(), NY)
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
        df = b.data.get_stock_bars(StockBarsRequest(symbol_or_symbols=symbols, start=start, end=stop,
                                                    timeframe=TimeFrame(s.bar_minutes, TimeFrameUnit.Minute),
                                                    feed=DataFeed.IEX)).df
        if df.empty:
            continue
        if dump is not None:
            dump.append(df)
        per = {}
        for sym, g in df.groupby(level=0):
            g = g.droplevel(0)
            g.index = pd.to_datetime(g.index, utc=True).tz_convert(NY)
            per[sym] = g[["open", "high", "low", "close", "volume"]].sort_index()
        for c in chunk:
            o = datetime.combine(c.date, c.open.time() if hasattr(c.open, "time") else c.open, NY)
            cl = datetime.combine(c.date, c.close.time() if hasattr(c.close, "time") else c.close, NY)
            day_bars = {k: v[(v.index >= o) & (v.index < cl)] for k, v in per.items()}
            day_bars = {k: v for k, v in day_bars.items() if not v.empty}
            pnl, trades = simulate_day(day_bars, s, equity)
            equity += pnl
            daily.append({"date": c.date.isoformat(), "pnl": round(pnl, 2)})
            for t in trades:
                t["date"] = c.date.isoformat()
            all_trades += trades
    daily_df, trades_df = pd.DataFrame(daily), pd.DataFrame(all_trades)
    report = summarize(daily_df, trades_df, 100_000.0)
    print(report)
    return daily_df, trades_df, report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=120)
    ap.add_argument("--out", default="backtest")
    ap.add_argument("--dump-bars", action="store_true", help="also save the raw 5-min bars for offline research")
    a = ap.parse_args()
    chunks = [] if a.dump_bars else None
    daily, trades, report = run(a.days, dump=chunks)
    from pathlib import Path
    out = Path(a.out)
    out.mkdir(exist_ok=True)
    if chunks:
        pd.concat(chunks).reset_index().to_csv(out / "bars.csv.gz", index=False)
    daily.to_csv(out / "daily.csv", index=False)
    trades.to_csv(out / "trades.csv", index=False)
    (out / "summary.txt").write_text(report + "\n")


if __name__ == "__main__":
    main()
