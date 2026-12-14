"""Thin wrapper around Alpaca. PAPER ONLY: `paper=True` is hard-coded and there
is deliberately no setting to change it. Going live would be a code change."""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
from alpaca.data.enums import DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockLatestTradeRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderClass, OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import (
    GetOrdersRequest,
    MarketOrderRequest,
    StopLossRequest,
    TakeProfitRequest,
)

NY = ZoneInfo("America/New_York")


def _keys():
    key = os.environ.get("ALPACA_API_KEY", "").strip()
    secret = os.environ.get("ALPACA_SECRET_KEY", "").strip()
    if not key or not secret:
        raise SystemExit("ALPACA_API_KEY / ALPACA_SECRET_KEY are not set (add them as GitHub repo secrets).")
    return key, secret


class Broker:
    def __init__(self):
        key, secret = _keys()
        self.trading = TradingClient(key, secret, paper=True)   # never live
        self.data = StockHistoricalDataClient(key, secret)

    # ---- account / clock ----
    def clock(self):
        return self.trading.get_clock()

    def account(self):
        return self.trading.get_account()

    def positions(self):
        return self.trading.get_all_positions()

    def orders_since(self, after: datetime):
        req = GetOrdersRequest(status=QueryOrderStatus.ALL, after=after, limit=500, nested=True)
        return self.trading.get_orders(filter=req)

    def asset(self, symbol: str):
        return self.trading.get_asset(symbol)

    # ---- market data (free IEX feed) ----
    def intraday_bars(self, symbols, start: datetime, minutes: int) -> dict:
        req = StockBarsRequest(
            symbol_or_symbols=list(symbols),
            timeframe=TimeFrame(minutes, TimeFrameUnit.Minute),
            start=start,
            feed=DataFeed.IEX,
        )
        df = self.data.get_stock_bars(req).df
        out = {}
        if df is None or df.empty:
            return out
        for sym, g in df.groupby(level=0):
            g = g.droplevel(0)
            g.index = pd.to_datetime(g.index, utc=True).tz_convert(NY)
            out[sym] = g[["open", "high", "low", "close", "volume"]].sort_index()
        return out

    def latest_price(self, symbol: str):
        req = StockLatestTradeRequest(symbol_or_symbols=symbol, feed=DataFeed.IEX)
        t = self.data.get_stock_latest_trade(req)
        return float(t[symbol].price) if symbol in t else None

    # ---- orders ----
    def submit_bracket(self, symbol, side, qty, take_profit, stop_price, client_order_id):
        req = MarketOrderRequest(
            symbol=symbol,
            qty=qty,
            side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
            time_in_force=TimeInForce.DAY,
            order_class=OrderClass.BRACKET,
            take_profit=TakeProfitRequest(limit_price=take_profit),
            stop_loss=StopLossRequest(stop_price=stop_price),
            client_order_id=client_order_id,
        )
        return self.trading.submit_order(req)

    def close_all(self):
        return self.trading.close_all_positions(cancel_orders=True)

    def cancel_all_orders(self):
        return self.trading.cancel_orders()

    def close_position(self, symbol):
        return self.trading.close_position(symbol)
