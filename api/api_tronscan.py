import re
from typing import Any, Dict, Optional

from api.api_base import ApiBaseClient

_TRON_ADDR_RE = re.compile(r"^T[1-9A-HJ-NP-Za-km-z]{33}$")


class TronscanClient(ApiBaseClient):
    BASE_URL = "https://apilist.tronscanapi.com/api"
    MAX_LIMIT = 50
    DEFAULT_TOKEN_LIMIT = 200

    def __init__(self, api_key: Optional[str] = None):
        key = (api_key or "").strip() or None
        super().__init__(
            api_key=key,
            auth_method="api_key" if key else "none",
            auth_header="TRON-PRO-API-KEY",
            timeout=15.0,
            max_retries=3,
        )

    @staticmethod
    def _clean_address(address: str) -> str:
        if not address or not address.strip():
            raise ValueError("address cannot be empty.")
        address = address.strip()
        if not _TRON_ADDR_RE.match(address):
            raise ValueError(f"Invalid Tron address: {address}")
        return address

    def get_trc20_transfers(
        self,
        address: str,
        contract_address: Optional[str] = None,
        limit: int = 20,
        start: int = 0,
    ) -> Optional[Dict[str, Any]]:
        params = {
            "address": self._clean_address(address),
            "limit": min(limit, self.MAX_LIMIT),
            "start": max(start, 0),
        }
        if contract_address:
            params["contract_address"] = contract_address
        return self._request(f"{self.BASE_URL}/token_trc20/transfers", params=params)

    # Alias for backward compatibility.
    def get_token_transfers(self, address, limit=20, start=0, token=None):
        return self.get_trc20_transfers(
            address=address,
            contract_address=token,
            limit=limit,
            start=start,
        )
