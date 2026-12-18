"""Fail-closed GUI policy for exchange order execution."""

LIVE_TRADING_DISABLED_MESSAGE = (
    "Live exchange trading is disabled in this build. Complete and review "
    "end-to-end Binance Spot Testnet validation before enabling real orders. "
    "Select Simulator for local practice; no live orders will be submitted."
)


def live_trading_block_reason(exchange: object) -> str | None:
    """Return a user-facing reason unless the bot is explicitly in Simulator mode."""
    if str(exchange or "").strip().lower() == "simulator":
        return None
    return LIVE_TRADING_DISABLED_MESSAGE
