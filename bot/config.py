"""All the knobs in one place. Change a number here, push, and the next run uses it."""

from dataclasses import dataclass, field

# Liquid, heavily traded US stocks and ETFs. Liquidity keeps fills close to
# the price the bot sees, which matters for a strategy with tight stops.
DEFAULT_UNIVERSE = [
    "SPY", "QQQ", "IWM",
    "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA",
    "AMD", "AVGO", "NFLX", "JPM", "BAC", "XOM", "COST", "UBER",
    "PLTR", "COIN", "MU", "SMCI",
]

# The index ETF used as the "market mood" filter: only buy breakouts when it
# is above its VWAP, only short breakdowns when it is below.
MARKET_SYMBOL = "SPY"


@dataclass(frozen=True)
class Settings:
    universe: list = field(default_factory=lambda: list(DEFAULT_UNIVERSE))

    # ---- Strategy: opening-range breakout (ORB) ----
    bar_minutes: int = 5
    opening_range_minutes: int = 15        # 9:30-9:45 ET defines the range
    entry_window_end: str = "13:30"         # ET; no new trades after this
    min_range_pct: float = 0.0025           # skip ranges tighter than 0.25% of price (noise)
    max_range_pct: float = 0.03             # skip ranges wider than 3% (stop too far)
    max_extension: float = 0.5              # don't chase: price must be within 0.5x range past the breakout level
    min_relative_volume: float = 2.0        # breakout bar volume vs. today's average bar (backtest: 1.2 lost money, 2.0 made money in both halves of the year)
    reward_to_risk: float = 3.0             # take-profit distance = 3x stop distance
    allow_shorts: bool = True
    min_price: float = 10.0

    # ---- Risk controls ----
    risk_per_trade_pct: float = 0.005       # lose at most 0.5% of equity if a stop is hit
    max_position_pct: float = 0.15          # no single position bigger than 15% of equity
    max_open_positions: int = 4
    max_trades_per_day: int = 8
    daily_loss_limit_pct: float = 0.02      # down 2% on the day -> close everything, stop for the day
    flatten_minutes_before_close: int = 20  # close everything this long before the bell


SETTINGS = Settings()
