"""Fail-closed GUI policy for exchange order execution."""

LIVE_TRADING_DISABLED_MESSAGE = (
    "Production live trading is not enabled. Binance Spot Testnet is available "
    "for controlled order-lifecycle validation; production orders remain blocked."
)


def live_trading_block_reason(exchange: object, testnet: object = False) -> str | None:
    """Allow local simulation and Binance Spot Testnet; block production exchanges."""
    exchange_id = str(exchange or "").strip().lower()
    if exchange_id == "simulator":
        return None
    if exchange_id == "binance" and testnet is True:
        return None
    return LIVE_TRADING_DISABLED_MESSAGE
