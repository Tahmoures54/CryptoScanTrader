"""Static contract tests for the local Premium checkout dialog."""

import ast
from pathlib import Path


def _premium_source():
    return (
        Path(__file__).resolve().parents[1]
        / "gui" / "dialogs" / "premium_window.py"
    ).read_text(encoding="utf-8")


def test_premium_dialog_is_valid_python():
    ast.parse(_premium_source())


def test_plan_prices_come_from_authoritative_config():
    tree = ast.parse(_premium_source())
    plan_assignment = next(
        node for node in tree.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        and any(
            isinstance(target, ast.Name) and target.id == "_PLANS"
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        )
    )
    names = {node.id for node in ast.walk(plan_assignment) if isinstance(node, ast.Name)}
    assert "PLAN_PRICE_MAP" in names


def test_payment_worker_is_backgrounded_but_checkout_is_disabled_for_release():
    source = _premium_source()
    assert "self._tx_entry = ttk.Entry(parent)" in source
    assert "threading.Thread(" in source
    assert "target=self._verification_worker" in source
    assert "self._win.after(0," in source
    assert "command=self._verify_and_activate" in source


def test_dialog_discloses_local_tampering_risk():
    source = _premium_source()
    assert "not tamper-proof" in source
    assert "TRC20" in source



def test_premium_copy_does_not_sell_unlimited_scans_or_invented_roi():
    source = _premium_source()
    assert "Higher market-scan allowance" not in source
    assert "_ROI_ROWS" not in source
    assert "Net annual benefit" not in source
    assert "40% of bad trades" not in source


def test_premium_copy_uses_the_separate_bot_trial_as_the_upgrade_boundary():
    source = _premium_source()
    assert "7-day trial" in source
    assert "Keep access to the Trading Bot after the separate 7-day bot trial" in source
    assert "Market Scanning" in source
    assert "Unlimited" in source
    assert "95% of retail traders lose" not in source
    assert "_TESTIMONIALS" not in source


def test_premium_checkout_is_disabled_consistently_in_all_user_entry_points():
    source = _premium_source()
    assert "PREMIUM_CHECKOUT_ENABLED = False" in source
    assert 'state="normal" if PREMIUM_CHECKOUT_ENABLED and WALLET_ADDRESS else "disabled"' in source
    assert "if not PREMIUM_CHECKOUT_ENABLED:" in source
    assert "Premium payments are disabled in this release. Do not send USDT." in source
    assert "Payments are disabled. Do not transfer funds." in source
    assert "self._build_steps_section(content)" in source
    assert 'state="normal" if PREMIUM_CHECKOUT_ENABLED else "disabled"' in source


def test_disabled_premium_dialog_does_not_solicit_payment_or_receipt():
    source = _premium_source()
    assert "Pay with USDT on TRON" not in source
    assert "Keep your transaction receipt" not in source
    assert "Premium plans are shown for reference only. Checkout is disabled in this release. Do not send USDT." in source
    assert "Payment activation is unavailable in this release. Do not transfer funds or submit a transaction hash." in source
