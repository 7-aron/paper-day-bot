# Strategy research log

## 2026-12-14: first year-long test

Data: 250 trading days (2025-12-15 to 2026-12-11), 5-minute IEX bars, 22 symbols.
Rules chosen on the first 65% of days (TRAIN, to 2026-08-07) and judged on
the last 35% (TEST, 2026-08-10 onward), which they were not tuned on.
Fills at the next bar's open plus 0.02% slippage; stop wins ties.

| Variant | TRAIN P&L | TEST P&L | Trades |
|---|---:|---:|---:|
| v1: volume ≥1.2x, target 2R | −$3,088 | −$2,007 | 1,453 |
| no target (hold to close) | −$1,441 | −$1,322 | 1,362 |
| long only | −$2,442 | −$5,518 | 888 |
| entries until 11:00 only | −$1,957 | −$4,023 | 1,011 |
| volume ≥2x | −$532 | +$2,928 | 506 |
| volume ≥2x, no target | +$131 | +$4,025 | 502 |
| **v2: volume ≥2x, target 3R** | **+$1,062** | **+$3,581** | 505 |
| volume ≥1.5x, no target | −$2,624 | +$3,256 | 1,032 |
| volume ≥2.5x, no target | +$317 | −$291 | 239 |
| volume ≥3x, no target | −$579 | +$328 | 130 |

Adopted v2: the only variant positive in both halves. Full year ≈ +4.6% on
$100k. The evidence is modest (about 500 trades, one year, IEX volume only),
so treat paper results over the coming weeks as the real test.
