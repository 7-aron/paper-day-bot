from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from bot import trader
from bot.config import Settings
from bot.report import build_trades
from bot.risk import AccountState, daily_loss_limit_hit, position_size, should_flatten, slots_available
from bot.strategy import Signal, Skip, evaluate, market_bias, plan_order

NY = ZoneInfo("America/New_York")
S = Settings(min_relative_volume=1.2, reward_to_risk=2.0)   # fixed values so the tests stay readable
DAY = datetime(2026, 12, 15, tzinfo=NY)


def bars_from(rows, start="09:30"):
    """rows: list of (open, high, low, close, volume) 5-min bars from 9:30."""
    h, m = map(int, start.split(":"))
    t0 = DAY.replace(hour=h, minute=m)
    idx = [t0 + timedelta(minutes=5 * i) for i in range(len(rows))]
    return pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=pd.DatetimeIndex(idx))


# Opening range 99-101 (2% of ~100), then a breakout bar.
OR = [(100, 101, 99.5, 100.5, 1000), (100.5, 100.8, 99, 99.5, 1000), (99.5, 100.6, 99.2, 100.2, 1000)]


def at(h, m):
    return DAY.replace(hour=h, minute=m)


def test_long_breakout_signal():
    b = bars_from(OR + [(100.2, 101.4, 100.1, 101.3, 3000)])
    r = evaluate("X", b, at(9, 50), 1, S)
    assert isinstance(r, Signal) and r.side == "buy"
    assert r.stop_price == 100.0 and r.range_high == 101 and r.range_low == 99


def test_incomplete_bar_is_ignored():
    b = bars_from(OR + [(100.2, 101.4, 100.1, 101.3, 3000)])
    r = evaluate("X", b, at(9, 48), 1, S)   # the 9:45 bar has not closed yet
    assert isinstance(r, Skip)


def test_no_signal_during_opening_range():
    assert isinstance(evaluate("X", bars_from(OR[:2]), at(9, 41), 1, S), Skip)


def test_long_blocked_when_market_down():
    b = bars_from(OR + [(100.2, 101.4, 100.1, 101.3, 3000)])
    r = evaluate("X", b, at(9, 50), -1, S)
    assert isinstance(r, Skip) and "market" in r.reason


def test_weak_volume_skipped():
    b = bars_from(OR + [(100.2, 101.4, 100.1, 101.3, 900)])
    assert "volume" in evaluate("X", b, at(9, 50), 1, S).reason


def test_extended_breakout_not_chased():
    b = bars_from(OR + [(100.2, 102.5, 100.1, 102.4, 3000)])   # >0.5x range past the high
    assert "extended" in evaluate("X", b, at(9, 50), 1, S).reason


def test_short_breakdown_signal():
    b = bars_from(OR + [(99.5, 99.6, 98.6, 98.7, 3000)])
    r = evaluate("X", b, at(9, 50), -1, S)
    assert isinstance(r, Signal) and r.side == "sell" and r.stop_price == 100.0


def test_range_too_tight_skipped():
    tight = [(100, 100.1, 99.95, 100.05, 1000)] * 3 + [(100.05, 100.2, 100, 100.15, 3000)]
    assert "tight" in evaluate("X", bars_from(tight), at(9, 50), 1, S).reason


def test_plan_order_reanchors_to_live_price():
    sig = Signal("X", "buy", 101.3, 100.0, 101, 99, 3.0, "")
    p = plan_order(sig, 101.5, S)
    assert p.entry_ref == 101.5 and p.stop_price == 100.0 and p.take_profit == 104.5
    assert isinstance(plan_order(sig, 102.5, S), Skip)   # ran away
    sp = plan_order(Signal("X", "sell", 98.7, 100.0, 101, 99, 3.0, ""), 98.8, S)
    assert sp.take_profit == pytest.approx(96.4) and sp.take_profit < sp.entry_ref < sp.stop_price


def test_market_bias():
    up = bars_from([(100, 101, 99.9, 100.9, 1000), (100.9, 102, 100.8, 101.9, 1000)])
    assert market_bias(up, at(9, 45), S) == 1


def test_position_size_respects_all_caps():
    # Risk cap: 0.5% of 100k = $500 / $1.5 risk = 333 shares; size cap: 15k / 101.5 = 147 shares.
    assert position_size(100_000, 400_000, 101.5, 1.5, S) == 147
    # Wide stop: risk cap binds.
    assert position_size(100_000, 400_000, 100, 5, S) == 100
    # Low buying power binds.
    assert position_size(100_000, 5_000, 100, 1, S) == 47
    assert position_size(100_000, 400_000, 100, 0, S) == 0


def test_daily_loss_limit_and_slots():
    a = AccountState(97_900, 100_000, 1, 0, 0, set())
    assert daily_loss_limit_hit(a, S)
    assert not daily_loss_limit_hit(AccountState(98_100, 100_000, 1, 0, 0, set()), S)
    assert slots_available(AccountState(1, 1, 1, 3, 7, set()), S) == 1
    assert slots_available(AccountState(1, 1, 1, 4, 0, set()), S) == 0


def test_should_flatten():
    close = at(16, 0)
    assert should_flatten(at(15, 41), close, S) and not should_flatten(at(15, 39), close, S)


# ---- full pass with a fake broker ----

class FakeBroker:
    def __init__(self, now, equity=100_000, last_equity=100_000, positions=(), orders=(), bars=None, price=101.5):
        self._now, self.eq, self.last_eq = now, equity, last_equity
        self._pos, self._orders, self._bars, self._price = list(positions), list(orders), bars or {}, price
        self.submitted, self.closed_all, self.closed = [], False, []

    def clock(self):
        return NS(timestamp=self._now, is_open=True, next_close=self._now.replace(hour=16, minute=0))

    def account(self):
        return NS(equity=self.eq, last_equity=self.last_eq, buying_power=4 * self.eq)

    def positions(self):
        return self._pos

    def orders_since(self, after):
        return self._orders

    def asset(self, s):
        return NS(shortable=True, easy_to_borrow=True)

    def intraday_bars(self, symbols, start, minutes):
        return self._bars

    def latest_price(self, s):
        return self._price

    def submit_bracket(self, *a):
        self.submitted.append(a)
        return NS(id="1")

    def close_all(self):
        self.closed_all = True

    def close_position(self, s):
        self.closed.append(s)


@pytest.fixture(autouse=True)
def tmp_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(trader, "LOG_DIR", tmp_path)


def spy_up():
    return bars_from([(600, 601, 599.5, 600.5, 1000)] * 3 + [(600.5, 602, 600.4, 601.9, 1500)])


def test_pass_places_bracket_order():
    s = Settings(universe=["X"], min_relative_volume=1.2, reward_to_risk=2.0)
    fb = FakeBroker(at(9, 51), bars={"X": bars_from(OR + [(100.2, 101.4, 100.1, 101.3, 3000)]), "SPY": spy_up()})
    trader.run(fb, s, now_override=at(9, 51))
    assert len(fb.submitted) == 1
    sym, side, qty, tp, stop, cid = fb.submitted[0]
    assert (sym, side, stop) == ("X", "buy", 100.0) and qty == 147 and tp == 104.5
    assert cid == "orb-2026-12-15-X"


def test_pass_does_not_retrade_symbol():
    s = Settings(universe=["X"], min_relative_volume=1.2, reward_to_risk=2.0)
    o = NS(client_order_id="orb-2026-12-15-X", status="filled", filled_qty="10", symbol="X")
    fb = FakeBroker(at(10, 1), orders=[o], bars={"X": bars_from(OR + [(100.2, 101.4, 100.1, 101.3, 3000)]), "SPY": spy_up()})
    trader.run(fb, s, now_override=at(10, 1))
    assert fb.submitted == []


def test_pass_flattens_on_daily_loss():
    fb = FakeBroker(at(11, 0), equity=97_500, positions=[NS(symbol="X", qty="10")])
    trader.run(fb, S, now_override=at(11, 0))
    assert fb.closed_all and fb.submitted == []


def test_pass_flattens_before_close():
    fb = FakeBroker(at(15, 45), positions=[NS(symbol="X", qty="10")])
    trader.run(fb, S, now_override=at(15, 45))
    assert fb.closed_all


def test_pass_closes_leftover_position():
    fb = FakeBroker(at(9, 35), positions=[NS(symbol="OLD", qty="5")])
    trader.run(fb, Settings(universe=["X"], min_relative_volume=1.2, reward_to_risk=2.0), now_override=at(9, 35))
    assert fb.closed == ["OLD"] and fb.submitted == []


# ---- report ----

def test_build_trades_pairs_entries_and_exits():
    t = datetime(2026, 12, 15, 15, tzinfo=NY)
    stop_leg = NS(filled_qty="10", filled_avg_price="99.9", order_type="stop")
    tp_leg = NS(filled_qty="0", filled_avg_price=None, order_type="limit")
    e1 = NS(id="a", client_order_id="orb-x-A", filled_qty="10", filled_avg_price="101", side="buy",
            symbol="A", legs=[tp_leg, stop_leg], filled_at=t, created_at=t)
    e2 = NS(id="b", client_order_id="orb-x-B", filled_qty="5", filled_avg_price="50", side="sell",
            symbol="B", legs=[NS(filled_qty="0", filled_avg_price=None, order_type="limit")], filled_at=t, created_at=t)
    close_b = NS(id="c", client_order_id="close-b", filled_qty="5", filled_avg_price="49", side="buy",
                 symbol="B", legs=None, filled_at=t, created_at=t)
    trades = {x.symbol: x for x in build_trades([e1, e2, close_b])}
    assert trades["A"].pnl == pytest.approx(-11.0) and trades["A"].exit_reason == "stop hit"
    assert trades["B"].pnl == pytest.approx(5.0) and trades["B"].side == "short"


# ---- backtest engine ----

def test_backtest_day_hits_target():
    from bot.backtest import simulate_day
    s = Settings(universe=["X"], min_relative_volume=1.2, reward_to_risk=2.0)
    rows = OR + [(100.2, 101.4, 100.1, 101.3, 3000), (101.3, 101.6, 101.2, 101.5, 1500),
                 (101.5, 105, 101.4, 104.8, 2000)] + [(104.8, 104.9, 104.7, 104.8, 1000)] * 70
    spy = bars_from([(600, 601, 599.5, 600.5, 1000)] * 3 + [(600.5, 602, 600.4, 601.9, 1500)] * 75)
    pnl, trades = simulate_day({"X": bars_from(rows), "SPY": spy}, s, 100_000)
    assert len(trades) == 1 and trades[0]["why"] == "target" and pnl > 0


def test_backtest_day_flattens_at_close():
    from bot.backtest import simulate_day
    s = Settings(universe=["X"], min_relative_volume=1.2, reward_to_risk=2.0)
    rows = OR + [(100.2, 101.4, 100.1, 101.3, 3000)] + [(101.3, 101.6, 101.2, 101.5, 1000)] * 74
    spy = bars_from([(600, 601, 599.5, 600.5, 1000)] * 3 + [(600.5, 602, 600.4, 601.9, 1500)] * 75)
    pnl, trades = simulate_day({"X": bars_from(rows), "SPY": spy}, s, 100_000)
    assert len(trades) == 1 and trades[0]["why"] == "end of day"


def test_report_end_to_end(tmp_path, monkeypatch):
    import bot.report as rep
    for name, val in [("REPORTS", tmp_path / "reports"), ("LOGS", tmp_path), ("TRADES_CSV", tmp_path / "t.csv"),
                      ("EQUITY_CSV", tmp_path / "e.csv")]:
        monkeypatch.setattr(rep, name, val)
    now = datetime(2026, 12, 15, 16, 15, tzinfo=NY)
    t = now.replace(hour=10)
    e = NS(id="a", client_order_id="orb-2026-12-15-A", filled_qty="10", filled_avg_price="101", side="buy",
           symbol="A", legs=[NS(filled_qty="10", filled_avg_price="104", order_type="limit")], filled_at=t, created_at=t)
    fb = NS(trading=NS(get_calendar=lambda req: [1]),
            account=lambda: NS(equity="100030", last_equity="100000"),
            orders_since=lambda after: [e])
    out = rep.run(fb, now)
    md = out.read_text()
    assert "+$30.00" in md and "target hit" in md and "| A | long | 10 |" in md
    assert (tmp_path / "e.csv").read_text().count("\n") == 2
    rep.run(fb, now)   # re-run same day replaces the equity row
    assert (tmp_path / "e.csv").read_text().count("\n") == 2
    assert (tmp_path / "t.csv").read_text().count("\n") == 2


def test_session_loop_runs_until_close(monkeypatch):
    import time as _t
    states = iter([True, True, False])
    calls = []

    class LB(FakeBroker):
        def clock(self):
            return NS(timestamp=at(10, 0), is_open=next(states), next_open=at(10, 0) + timedelta(days=1),
                      next_close=at(16, 0))

    monkeypatch.setattr(trader, "run", lambda b, s=None: calls.append(1) or 0)
    monkeypatch.setattr(_t, "sleep", lambda x: None)
    assert trader.session_loop(LB(at(10, 0)), max_minutes=10) == 0   # market closed -> done
    assert len(calls) == 2


def test_session_loop_hands_over_when_budget_runs_out(monkeypatch):
    import time as _t
    clock = [0.0]
    monkeypatch.setattr(_t, "monotonic", lambda: clock[0])
    monkeypatch.setattr(_t, "sleep", lambda x: clock.__setitem__(0, clock[0] + x))
    monkeypatch.setattr(trader, "run", lambda b, s=None: 0)

    class OpenB(FakeBroker):
        def clock(self):
            return NS(timestamp=at(15, 0), is_open=True, next_open=at(9, 30), next_close=at(16, 0))

    assert trader.session_loop(OpenB(at(15, 0)), max_minutes=12) == 3


def test_report_skips_while_market_open(tmp_path, monkeypatch):
    import bot.report as rep
    fb = NS(clock=lambda: NS(is_open=True))
    assert rep.run(fb, datetime(2026, 12, 15, 10, 25, tzinfo=NY)) is None
