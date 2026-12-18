"""Regression guard: the bot panel backtest must use the real research engine.

The panel module imports tkinter, which is not always available in CI, so the
checks parse the source with ``ast`` instead of importing it.
"""
from __future__ import annotations

import ast
from pathlib import Path

PANEL = Path(__file__).resolve().parents[1] / "gui" / "dialogs" / "bot_panel.py"


def _function(tree: ast.AST, name: str) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found in bot_panel.py")


def _names_used(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def test_backtest_worker_uses_research_engine_not_placeholders():
    source = PANEL.read_text(encoding="utf-8")
    tree = ast.parse(source)
    worker = _function(tree, "_backtest_worker")

    used = _names_used(worker)
    assert "run_strategy_backtest" in used
    assert "BinanceHistoricalDataProvider" in used

    # Hard-coded sample figures must never come back.
    assert "62.5" not in source
    assert "312.40" not in source


def test_backtest_strategy_labels_map_to_registered_strategies():
    from ast import literal_eval

    tree = ast.parse(PANEL.read_text(encoding="utf-8"))
    mapping = None
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "_BT_STRATEGY_IDS":
            mapping = literal_eval(node.value)
    assert mapping is not None, "_BT_STRATEGY_IDS mapping missing"

    registry_src = (PANEL.parents[2] / "analysis" / "indicator_strategies.py").read_text(encoding="utf-8")
    for strategy_id in mapping.values():
        assert f'"{strategy_id}"' in registry_src, f"{strategy_id} is not a registered strategy"
