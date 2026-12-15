# Paper day-trading bot

An automated intraday trading bot for an **Alpaca paper account** (fake money,
real US market prices). It trades on its own during US market hours, never
holds anything overnight, and emails a P&L summary every evening.

> Paper only. The code hard-codes Alpaca's paper endpoint and there is no
> setting to switch to real money. Going live would be a deliberate code change.

## What it does

**Strategy: opening-range breakout.** The first 15 minutes of the session
(9:30–9:45 New York time, 14:30–14:45 UK in winter) set a high and a low.
After that, if a liquid stock closes a 5-minute bar *above* that high on
at least 2x its average volume so far today, above its VWAP, while the market (SPY) is also above
its VWAP, the bot buys. The mirror image (break *below* the low in a weak
market) is a short. It won't chase a move that has already run more than half
a range, and it stops looking for new trades at 13:30 New York time.

**Every trade is a bracket order**: entry, stop-loss and take-profit go to the
broker together, so the exits work even between bot runs.

## Risk controls (all in `bot/config.py`)

| Rule | Setting |
|---|---|
| Max loss per trade (if the stop is hit) | 0.5% of the account |
| Max size of one position | 15% of the account |
| Stop-loss | middle of the opening range |
| Take-profit | 3× the stop distance |
| Max open positions at once | 4 |
| Max trades per day | 8, one per stock |
| Daily loss limit | down 2% on the day → close everything, stop until tomorrow |
| Flat by close | everything closed 20 minutes before the bell |
| Leftovers | anything held that wasn't opened today is closed |

## How it runs

GitHub Actions, no computer needed:

- **Trading session (paper)** starts automatically before the US open each
  weekday and checks every 5 minutes until everything is closed at the end of
  the day. Each check reads the account fresh from Alpaca.
- **Trade once (paper)** (run by hand) does a single check.
- **Daily P&L report** runs at 21:15 UTC on weekdays. It writes
  `reports/DATE.md`, updates `trades.csv` and `equity.csv`, and opens a GitHub
  issue with the summary, which GitHub emails to you.
- **Check connection** (run by hand) proves the keys work.
- **Backtest** (run by hand) replays the exact rules over past days.

Every order the bot places, and why, is written to `logs/DATE.jsonl`.

## Setup

1. Alpaca paper account → API Keys → Generate.
2. In this repo: Settings → Secrets and variables → Actions → New repository
   secret: `ALPACA_API_KEY` and `ALPACA_SECRET_KEY`.
3. Actions tab → **Check connection** → Run workflow.

## Develop

```
pip install -r requirements-dev.txt
python -m pytest -q
```
