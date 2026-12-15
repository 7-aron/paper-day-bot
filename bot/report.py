"""End-of-day report: rebuilds today's trades from Alpaca's order history,
writes reports/DATE.md, appends trades.csv and equity.csv, and prints the
markdown path so the workflow can post it as a GitHub issue (which emails you)."""

from __future__ import annotations

import csv
import json
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"
LOGS = ROOT / "logs"
TRADES_CSV = ROOT / "trades.csv"
EQUITY_CSV = ROOT / "equity.csv"


def _val(x):
    return getattr(x, "value", x)


def _f(x):
    return float(x) if x not in (None, "") else 0.0


@dataclass
class Trade:
    symbol: str
    side: str          # long / short
    qty: float
    entry: float
    exit: float
    exit_reason: str
    pnl: float


def build_trades(orders, prefix="orb"):
    """Pair each filled bracket entry with its exit fills."""
    entries = [o for o in orders if (o.client_order_id or "").startswith(prefix + "-") and _f(o.filled_qty) > 0]
    entry_ids = {str(o.id) for o in entries}
    # Exits not inside a bracket (flatten / loss-limit / leftover closes), by symbol.
    loose = {}
    for o in orders:
        if str(o.id) in entry_ids or (o.client_order_id or "").startswith(prefix + "-"):
            continue
        if _f(o.filled_qty) > 0:
            loose.setdefault(o.symbol, []).append(o)

    trades = []
    for e in sorted(entries, key=lambda o: o.filled_at or o.created_at):
        qty = _f(e.filled_qty)
        entry_px = _f(e.filled_avg_price)
        long = _val(e.side) == "buy"
        filled_value, filled_qty, reasons = 0.0, 0.0, []
        for leg in (e.legs or []):
            q = _f(leg.filled_qty)
            if q > 0:
                filled_value += q * _f(leg.filled_avg_price)
                filled_qty += q
                reasons.append("target hit" if _val(leg.order_type) == "limit" else "stop hit")
        remaining = qty - filled_qty
        for o in loose.get(e.symbol, []):
            if remaining <= 0:
                break
            if (_val(o.side) == "sell") != long:
                continue
            q = min(remaining, _f(o.filled_qty))
            filled_value += q * _f(o.filled_avg_price)
            filled_qty += q
            remaining -= q
            reasons.append("closed by bot")
        if filled_qty <= 0:
            trades.append(Trade(e.symbol, "long" if long else "short", qty, entry_px, 0.0, "still open", 0.0))
            continue
        exit_px = filled_value / filled_qty
        pnl = (exit_px - entry_px) * filled_qty * (1 if long else -1)
        trades.append(Trade(e.symbol, "long" if long else "short", qty, entry_px, round(exit_px, 4),
                            " + ".join(dict.fromkeys(reasons)), round(pnl, 2)))
    return trades


def reasons_from_log(day):
    why = {}
    p = LOGS / f"{day}.jsonl"
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("event") == "enter":
                why[r["symbol"]] = r.get("why", "")
    return why


def starting_equity(today_last_equity):
    if EQUITY_CSV.exists():
        rows = list(csv.DictReader(EQUITY_CSV.open()))
        if rows:
            return float(rows[0]["start_equity"])
    return today_last_equity


def render(day, equity, last_equity, trades, why, start_eq):
    day_pnl = equity - last_equity
    day_pct = day_pnl / last_equity if last_equity else 0.0
    total = equity - start_eq
    total_pct = total / start_eq if start_eq else 0.0
    closed = [t for t in trades if t.exit_reason != "still open"]
    wins = [t for t in closed if t.pnl > 0]
    losses = [t for t in closed if t.pnl < 0]
    lines = [
        f"# Daily P&L — {day} (paper account)",
        "",
        f"**Today: {'+' if day_pnl >= 0 else '−'}${abs(day_pnl):,.2f} ({day_pct:+.2%})**  ",
        f"Account value: ${equity:,.2f}  ",
        f"Since the bot started: {'+' if total >= 0 else '−'}${abs(total):,.2f} ({total_pct:+.2%})",
        "",
        f"Trades: {len(trades)} · Wins: {len(wins)} · Losses: {len(losses)}"
        + (f" · Win rate: {len(wins)/len(closed):.0%}" if closed else ""),
        "",
    ]
    if trades:
        lines += ["| Stock | Direction | Shares | Entry | Exit | P&L | How it ended | Why it entered |",
                  "|---|---|---:|---:|---:|---:|---|---|"]
        for t in trades:
            lines.append(f"| {t.symbol} | {t.side} | {t.qty:g} | ${t.entry:,.2f} | "
                         f"{'—' if not t.exit else f'${t.exit:,.2f}'} | "
                         f"{'+' if t.pnl >= 0 else '−'}${abs(t.pnl):,.2f} | {t.exit_reason} | {why.get(t.symbol, '')} |")
    else:
        lines.append("No trades today: no stock met every entry rule.")
    lines += ["", "_Paper trading only. No real money is involved._"]
    return "\n".join(lines) + "\n"


def run(broker, now_ny):
    from alpaca.trading.requests import GetCalendarRequest

    day = now_ny.date()
    if getattr(broker, "clock", None) and broker.clock().is_open:
        print("Market is still open; the report runs after the close.")
        return None
    cal = broker.trading.get_calendar(GetCalendarRequest(start=day, end=day))
    if not cal:
        print("Market was closed today; no report.")
        return None
    acct = broker.account()
    equity, last_equity = float(acct.equity), float(acct.last_equity)
    start = now_ny.replace(hour=0, minute=0, second=0, microsecond=0)
    orders = broker.orders_since(start)
    orders = [o for o in orders if o.created_at.astimezone(now_ny.tzinfo) >= start]
    trades = build_trades(orders)
    ds = day.isoformat()
    start_eq = starting_equity(last_equity)
    md = render(ds, equity, last_equity, trades, reasons_from_log(ds), start_eq)

    REPORTS.mkdir(exist_ok=True)
    out = REPORTS / f"{ds}.md"
    out.write_text(md)

    old_rows = list(csv.reader(TRADES_CSV.open()))[1:] if TRADES_CSV.exists() else []
    with TRADES_CSV.open("w", newline="") as f:   # rewrite so a re-run never duplicates a day
        w = csv.writer(f)
        w.writerow(["date", "symbol", "side", "qty", "entry", "exit", "pnl", "exit_reason"])
        w.writerows(r for r in old_rows if r and r[0] != ds)
        for t in trades:
            w.writerow([ds, t.symbol, t.side, t.qty, t.entry, t.exit, t.pnl, t.exit_reason])

    rows = list(csv.DictReader(EQUITY_CSV.open())) if EQUITY_CSV.exists() else []
    rows = [r for r in rows if r["date"] != ds]
    rows.append({"date": ds, "equity": f"{equity:.2f}", "day_pnl": f"{equity - last_equity:.2f}",
                 "start_equity": f"{start_eq:.2f}"})
    with EQUITY_CSV.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "equity", "day_pnl", "start_equity"])
        w.writeheader()
        w.writerows(rows)
    print(md)
    return out


def main():
    from .broker import NY, Broker
    b = Broker()
    now = b.clock().timestamp.astimezone(NY)
    out = run(b, now)
    if out:
        # Tell the workflow where the report is and what to title the issue.
        title = out.read_text().splitlines()[0].lstrip("# ").strip()
        today_line = out.read_text().splitlines()[2].strip("* ").split("**")[0]
        gh_out = __import__("os").environ.get("GITHUB_OUTPUT")
        if gh_out:
            with open(gh_out, "a") as f:
                f.write(f"report={out}\ntitle={title} — {today_line}\n")
    sys.exit(0)


if __name__ == "__main__":
    main()
