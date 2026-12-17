"""Regression tests for the simulator's candle clock."""

import trading.exchange_simulator as simulator_module
from trading.exchange_simulator import SimulatorClient


def _simulator():
    return SimulatorClient(
        symbols=["BTCUSDT"],
        initial_prices={"BTCUSDT": 50_000.0},
        history_interval="1m",
        history_seed_candles=3,
        fee_rate=0.001,
    )


def test_update_prices_does_not_advance_clock_without_a_new_candle(monkeypatch):
    simulator = _simulator()
    start_clock = simulator.current_time
    start_count = len(simulator.price_history["BTCUSDT"])
    start_wall = simulator._last_price_update_ts["BTCUSDT"]
    monkeypatch.setattr(simulator_module.time, "time", lambda: start_wall + 10)
    simulator.update_prices()
    assert simulator.current_time == start_clock
    assert len(simulator.price_history["BTCUSDT"]) == start_count


def test_update_prices_advances_clock_once_when_a_candle_is_appended(monkeypatch):
    simulator = _simulator()
    start_clock = simulator.current_time
    start_count = len(simulator.price_history["BTCUSDT"])
    start_wall = simulator._last_price_update_ts["BTCUSDT"]
    monkeypatch.setattr(
        simulator_module.time, "time",
        lambda: start_wall + simulator.history_interval_ms / 1000 + 1,
    )
    simulator.update_prices()
    assert simulator.current_time == start_clock + simulator.history_interval_ms
    assert len(simulator.price_history["BTCUSDT"]) == start_count + 1


def test_force_update_prices_advances_clock_without_wall_clock_wait():
    simulator = _simulator()
    start_clock = simulator.current_time
    start_count = len(simulator.price_history["BTCUSDT"])
    simulator.force_update_prices()
    assert simulator.current_time == start_clock + simulator.history_interval_ms
    assert len(simulator.price_history["BTCUSDT"]) == start_count + 1
