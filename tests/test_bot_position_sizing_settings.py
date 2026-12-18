"""Regression tests for explicit bot position-sizing configuration."""

import ast
from pathlib import Path

from trading.utils import calculate_position_size


ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "gui" / "dialogs" / "bot_panel.py"


def test_fixed_mode_uses_quote_amount_not_risk_percent():
    qty = calculate_position_size(
        symbol="BTC/USDT",
        entry_price=100.0,
        balance=1_000.0,
        risk_percent=2.0,
        stop_loss_percent=2.0,
        mode="fixed",
        fixed_amount=50.0,
    )
    assert qty == 0.5


def test_risk_percent_mode_sizes_from_stop_distance_and_caps_allocation():
    qty = calculate_position_size(
        symbol="BTC/USDT",
        entry_price=100.0,
        balance=1_000.0,
        risk_percent=2.0,
        stop_loss_percent=2.0,
        mode="risk_percent",
        fixed_amount=50.0,
    )
    # 2% account risk / 2% stop distance = 100% notional,
    # then the existing 95% balance-allocation cap applies.
    assert qty == 9.5


def test_bot_settings_expose_and_persist_the_actual_position_sizing_mode():
    source = PANEL.read_text(encoding="utf-8")
    tree = ast.parse(source)
    settings = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "BotSettingsWindow"
    )
    methods = {
        node.name: node for node in settings.body
        if isinstance(node, ast.FunctionDef)
    }
    risk_ui = ast.get_source_segment(source, methods["_build_risk_section"])
    save_ui = ast.get_source_segment(source, methods["_save"])

    assert "Position sizing mode:" in risk_ui
    assert '"fixed", "risk_percent"' in risk_ui
    assert "Fixed position amount (quote):" in risk_ui
    assert "self.config.position_size_mode = self._position_size_mode_var.get()" in save_ui
    assert "self.config.fixed_position_quote = float(self._fixed_position_quote_var.get())" in save_ui
    assert "self.config.position_size_mode not in {\"fixed\", \"risk_percent\"}" in save_ui
