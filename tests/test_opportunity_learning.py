from datetime import datetime, timedelta
import sqlite3

import pytest

from learning.opportunity_learning import OpportunityLearning


def _row(price=100.0, signal="Buy Signal", **extra):
    row = {
        "Symbol": "BTC",
        "Price": price,
        "Signal": signal,
        "RSI": 42.0,
        "MACD": 1.2,
        "ADX": 28.0,
        "ATR %": 2.0,
        "1h Change (%)": 0.8,
        "24h Change (%)": 2.5,
        "Volume": 2_000_000,
        "Market Cap": 100_000_000,
        "Quality": 0.8,
        "Score": 75,
    }
    row.update(extra)
    return row


def test_observes_directional_signals_and_labels_unexecuted_opportunity(tmp_path):
    service = OpportunityLearning(tmp_path / "opportunities.sqlite3")
    start = datetime(2026, 1, 1, 10, 0)
    result = service.observe_market([_row()], observed_at=start)
    assert result["new_signals"] == 1

    # Target is 7%; net return includes conservative fees and slippage.
    service.observe_market([_row(108.0)], observed_at=start + timedelta(minutes=5))
    summary = service.get_summary()
    assert summary["missed_wins"] == 1
    assert summary["training_samples"] == 1
    recent = service.get_recent_opportunities(5)
    closed = [item for item in recent if item["status"] == "closed"]
    assert closed[0]["execution_status"] == "unexecuted"
    assert closed[0]["outcome"] == "win"
    assert closed[0]["net_return_pct"] == pytest.approx(6.7)


def test_ambiguous_bar_uses_conservative_stop_first_rule(tmp_path):
    service = OpportunityLearning(tmp_path / "opportunities.sqlite3")
    start = datetime(2026, 1, 1, 10, 0)
    service.observe_market([_row()], observed_at=start)
    service.observe_market(
        [_row(102.0, **{"Observation High": 108.0, "Observation Low": 96.0})],
        observed_at=start + timedelta(minutes=5),
    )
    item = service.get_recent_opportunities(1)[0]
    assert item["status"] == "closed"
    assert item["exit_reason"] == "stop_loss"
    assert item["outcome"] == "loss"
    assert item["net_return_pct"] == pytest.approx(-3.3)


def test_short_signal_is_evaluated_in_its_own_direction(tmp_path):
    service = OpportunityLearning(tmp_path / "opportunities.sqlite3")
    start = datetime(2026, 1, 1, 10, 0)
    service.observe_market([_row(signal="Strong Sell")], observed_at=start)
    service.observe_market(
        [_row(92.0, signal="Strong Sell")],
        observed_at=start + timedelta(minutes=5),
    )
    item = service.get_recent_opportunities(2)[0]
    assert item["side"] == "short"
    assert item["outcome"] == "win"


def test_paper_trade_outcome_overrides_simulated_signal_result(tmp_path):
    service = OpportunityLearning(tmp_path / "opportunities.sqlite3")
    start = datetime(2026, 1, 1, 10, 0)
    service.observe_market([_row()], observed_at=start)
    result = service.sync_paper_trades([{
        "trade_uid": "paper-1",
        "symbol": "BTC",
        "side": "long",
        "entry_time": start.isoformat(),
        "entry_price": 100.0,
        "status": "closed",
        "pnl_pct_net": 1.25,
        "pnl_amount": 1.25,
        "exit_reason": "Take Profit",
        "exit_time": (start + timedelta(minutes=30)).isoformat(),
        "entry_indicators": {"RSI": 42.0, "ADX": 28.0},
    }])
    assert result["linked"] == 1
    assert result["labeled"] == 1
    item = service.get_recent_opportunities(1)[0]
    assert item["source"] == "paper"
    assert item["execution_status"] == "paper"
    assert item["net_return_pct"] == pytest.approx(1.25)


def test_live_real_source_is_rejected_by_training_ledger(tmp_path):
    service = OpportunityLearning(tmp_path / "opportunities.sqlite3")
    with pytest.raises(sqlite3.IntegrityError):
        with service._connect() as conn:
            conn.execute(
                "INSERT INTO opportunities "
                "(opportunity_id,symbol,side,signal,observed_at,entry_price,stop_loss_pct,"
                "take_profit_pct,expires_at,last_price,source,features_json) "
                "VALUES ('real-1','BTC','long','Live','2026-01-01',100,3,7,"
                "'2026-01-02',100,'real','{}')"
            )


def test_model_trains_only_after_minimum_labeled_data_and_uses_holdout(tmp_path):
    service = OpportunityLearning(tmp_path / "opportunities.sqlite3")
    start = datetime(2026, 1, 1)
    for index in range(60):
        is_win = index % 2 == 0
        service.record_backtest_sample(
            sample_id=f"bt-{index}",
            symbol="BTC" if index % 3 else "ETH",
            side="long",
            entry_price=100.0,
            net_return_pct=1.0 if is_win else -1.0,
            features={
                "RSI": 35.0 if is_win else 75.0,
                "ADX": 30.0 if is_win else 12.0,
                "1h Change (%)": 1.0 if is_win else -1.0,
                "24h Change (%)": 2.0 if is_win else -2.0,
                "Volume": 1_000_000,
                "Quality": 0.8 if is_win else 0.2,
            },
            observed_at=start + timedelta(hours=index),
        )

    # Backtest wins are training samples, not missed live-scanner opportunities.
    assert service.get_summary()["missed_wins"] == 0
    result = service.train()
    assert result["trained"] is True
    assert result["samples"] == 60
    assert result["train_samples"] == 48
    assert result["holdout_samples"] == 12
    assert service.model_path.exists()
    assert service.predict_probability(_row(), "long") is not None


def test_training_refuses_small_dataset(tmp_path):
    service = OpportunityLearning(tmp_path / "opportunities.sqlite3")
    result = service.train()
    assert result["trained"] is False
    assert result["reason"] == "need_at_least_40_labeled_samples"


def test_real_exchange_bot_does_not_write_trade_outcomes_to_learner():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "trading" / "trader.py").read_text(
        encoding="utf-8"
    )
    assert "self.learner.record_entry(" not in source
    assert "self.learner.record_exit(" not in source



def test_paper_rejection_reason_is_attached_to_unexecuted_signal(tmp_path):
    service = OpportunityLearning(tmp_path / "opportunities.sqlite3")
    service.observe_market([_row()], observed_at=datetime.now())
    updated = service.mark_execution_decisions({"BTC": "below_minimum_volume"})
    assert updated == 1
    item = service.get_recent_opportunities(1)[0]
    assert item["execution_reason"] == "below_minimum_volume"
