"""Regression checks for Bot entitlement revalidation at trade-entry boundaries."""

import ast
from pathlib import Path


BOT_PANEL = (
    Path(__file__).resolve().parents[1]
    / "gui" / "dialogs" / "bot_panel.py"
)


def _methods():
    tree = ast.parse(BOT_PANEL.read_text(encoding="utf-8"))
    panel = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "TradingBotPanel"
    )
    return {
        node.name: node
        for node in panel.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _calls(method):
    return {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }


def test_current_access_helper_reads_authoritative_app_gate_and_fails_closed():
    methods = _methods()
    assert "_has_current_access" in methods
    calls = _calls(methods["_has_current_access"])
    assert "_has_bot_access" in calls
    assert "bool" in {
        node.func.id for node in ast.walk(methods["_has_current_access"])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }


def test_every_new_entry_path_revalidates_bot_entitlement():
    methods = _methods()
    for name in ("start_bot", "_execute_bot_trade", "_toggle_auto_trade", "_auto_trade_worker"):
        assert name in methods
        assert "_has_current_access" in _calls(methods[name]), name


def test_bot_access_expiry_does_not_implicitly_stop_position_management():
    source = BOT_PANEL.read_text(encoding="utf-8")
    # Access gates reject new starts/entries; explicit stop remains operator-controlled
    # so existing positions can continue to be monitored and protected.
    assert "def stop_bot(self)" in source
    assert "Existing positions are not stopped by this access check." in source
