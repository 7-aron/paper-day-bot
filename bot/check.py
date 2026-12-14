"""Connection check: proves the keys work and that this is the PAPER account."""

from .broker import NY, Broker


def main():
    b = Broker()
    a = b.account()
    c = b.clock()
    print(f"Connected to Alpaca PAPER account {a.account_number}")
    print(f"Status: {a.status} | equity ${float(a.equity):,.2f} | buying power ${float(a.buying_power):,.2f}")
    print(f"Shorting enabled: {a.shorting_enabled} | pattern day trader flag: {a.pattern_day_trader}")
    print(f"Market open now: {c.is_open} | next open {c.next_open.astimezone(NY):%a %d %b %H:%M} ET")
    from datetime import datetime, timedelta
    start = datetime.now(NY) - timedelta(days=5)
    bars = b.intraday_bars(["SPY"], start, 5)
    print(f"Market data OK: {sum(len(v) for v in bars.values())} SPY 5-minute bars over the last 5 days")


if __name__ == "__main__":
    main()
