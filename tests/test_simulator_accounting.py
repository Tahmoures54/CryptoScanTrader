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


def test_market_buy_reports_the_quote_currency_fee():
    simulator = _simulator({"USDT": 1_000.0})

    order = simulator.place_order("BTC/USDT", "buy", "market", 1.0)

    assert order["status"] == "filled"
    assert order["fee"]["currency"] == "USDT"
    assert order["fee"]["cost"] == order["executed_price"] * order["executed_qty"] * 0.002


def test_market_sell_reports_the_quote_currency_fee():
    simulator = _simulator({"USDT": 0.0, "BTC": 2.0})

    order = simulator.place_order("BTC/USDT", "sell", "market", 1.0)

    assert order["status"] == "filled"
    assert order["fee"]["currency"] == "USDT"
    assert order["fee"]["cost"] == order["executed_price"] * order["executed_qty"] * 0.002



def test_simulator_restores_balances_fills_history_and_clock(tmp_path):
    state_file = tmp_path / "paper-state.json"
    first = SimulatorClient(
        initial_balances={"USDT": 1_000.0},
        symbols=["BTCUSDT"],
        initial_prices={"BTCUSDT": 100.0},
        spread_percent=0.0,
        history_interval="1m",
        history_seed_candles=3,
        fee_rate=0.002,
        state_file=str(state_file),
    )
    order = first.place_order("BTC/USDT", "buy", "market", 1.0)
    first.force_update_prices()
    expected_balances = first.get_balances()
    expected_time = first.current_time
    expected_history = first.get_klines("BTC/USDT", "1m", 3)

    restored = SimulatorClient(
        initial_balances={"USDT": 1_000.0},
        symbols=["BTCUSDT"],
        initial_prices={"BTCUSDT": 999.0},
        spread_percent=0.0,
        history_interval="1m",
        history_seed_candles=3,
        fee_rate=0.002,
        state_file=str(state_file),
    )

    assert restored.get_balances() == expected_balances
    assert restored.current_time == expected_time
    assert restored.get_order_status("BTC/USDT", order["order_id"])["status"] == "filled"
    assert restored.get_order_history("BTC/USDT", 1)[0]["fee"] == order["fee"]
    assert restored.get_klines("BTC/USDT", "1m", 3) == expected_history


def test_simulator_restores_open_limit_orders_and_can_cancel_them(tmp_path):
    state_file = tmp_path / "paper-state.json"
    kwargs = dict(
        initial_balances={"USDT": 1_000.0},
        symbols=["BTCUSDT"],
        initial_prices={"BTCUSDT": 100.0},
        spread_percent=0.0,
        history_interval="1m",
        history_seed_candles=3,
        state_file=str(state_file),
    )
    first = SimulatorClient(**kwargs)
    order = first.place_order("BTC/USDT", "buy", "limit", 0.1, price=1.0)

    restored = SimulatorClient(**kwargs)
    assert restored.get_open_orders("BTC/USDT")[0]["order_id"] == order["order_id"]
    canceled = restored.cancel_order("BTC/USDT", order["order_id"])
    assert canceled["status"] == "canceled"


def test_corrupt_simulator_state_fails_closed(tmp_path):
    state_file = tmp_path / "paper-state.json"
    state_file.write_text("{broken", encoding="utf-8")
    import pytest

    with pytest.raises(RuntimeError, match="could not be restored safely"):
        SimulatorClient(
            initial_balances={"USDT": 1_000.0},
            symbols=["BTCUSDT"],
            initial_prices={"BTCUSDT": 100.0},
            history_interval="1m",
            history_seed_candles=3,
            state_file=str(state_file),
        )
