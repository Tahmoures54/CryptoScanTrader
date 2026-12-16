"""Static contract tests for the desktop Premium purchase dialog."""

import ast
from pathlib import Path


def _premium_dialog_tree():
    source = (
        Path(__file__).resolve().parents[1]
        / "gui"
        / "dialogs"
        / "premium_window.py"
    ).read_text(encoding="utf-8")
    return ast.parse(source)


def test_premium_dialog_is_valid_python():
    _premium_dialog_tree()


def test_plan_prices_come_from_authoritative_config():
    tree = _premium_dialog_tree()
    plan_assignment = next(
        node
        for node in tree.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        and any(
            isinstance(target, ast.Name) and target.id == "_PLANS"
            for target in (
                node.targets if isinstance(node, ast.Assign) else [node.target]
            )
        )
    )
    referenced_names = {
        node.id for node in ast.walk(plan_assignment) if isinstance(node, ast.Name)
    }
    assert "PLAN_PRICE_MAP" in referenced_names


def test_premium_dialog_supplies_tronscan_fetch_function():
    tree = _premium_dialog_tree()
    verifier_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "verify_usdt_transaction"
    ]
    assert verifier_calls
    assert any(
        any(keyword.arg == "fetch_func" for keyword in call.keywords)
        for call in verifier_calls
    )


def test_transaction_hash_validation_is_strict():
    tree = _premium_dialog_tree()
    source_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "fullmatch"
    ]
    assert source_calls
