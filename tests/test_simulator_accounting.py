"""Regression tests for reported simulator commissions."""

from trading.exchange_simulator import SimulatorClient


def _simulator(balances):
    return SimulatorClient(
        initial_balances=balances,
        symbols=["BTCUSDT"],
        initial_prices={"BTCUSDT": 100.0},
        spread_percent=0.0,
        history_interval="1m",
        history_seed_candles=2,
        fee_rate=0.002,
    )


def test_market_buy_reports_quote_currency_fee():
    simulator = _simulator({"USDT": 1000.0})
    order = simulator.place_order("BTC/USDT", "buy", "market", 1.0)
    assert order["status"] == "filled"
    assert order["fee"]["currency"] == "USDT"
    assert order["fee"]["cost"] == order["executed_price"] * order["executed_qty"] * 0.002


def test_market_sell_reports_quote_currency_fee():
    simulator = _simulator({"USDT": 0.0, "BTC": 2.0})
    order = simulator.place_order("BTC/USDT", "sell", "market", 1.0)
    assert order["status"] == "filled"
    assert order["fee"]["currency"] == "USDT"
    assert order["fee"]["cost"] == order["executed_price"] * order["executed_qty"] * 0.002
