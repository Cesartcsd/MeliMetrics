import json
import re
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

import httpx

from .logging import log_sync_stage
from .security import canonical_request, sign

BROKER_ERROR_CODES = frozenset({
    "INVALID_SIGNATURE", "INVALID_OPERATION", "ACCOUNT_NOT_ACTIVE", "OAUTH_NOT_CONFIGURED",
    "TOKEN_ROTATION_CONFLICT", "REFRESH_REQUIRED", "REFRESH_REJECTED", "OPERATION_FAILED",
})


class AccessTokenBroker(Protocol):
    async def lease(self, organization_id: UUID, seller_account_id: UUID) -> str: ...


class SyntheticAccessTokenBroker:
    async def lease(self, organization_id: UUID, seller_account_id: UUID) -> str:
        return f"synthetic.{organization_id}.{seller_account_id}"


class EdgeTokenBroker:
    def __init__(self, client: httpx.AsyncClient, url: str, hmac_key: str) -> None:
        self._client = client
        self._url = url
        self._hmac_key = hmac_key

    async def lease(self, organization_id: UUID, seller_account_id: UUID) -> str:
        payload = json.dumps(
            {
                "operation": "lease",
                "organizationId": str(organization_id),
                "accountId": str(seller_account_id),
            },
            separators=(",", ":"),
        ).encode("utf-8")
        timestamp = str(int(datetime.now(UTC).timestamp() * 1000))
        nonce = f"pipeline-{uuid4()}"
        # O runtime Edge recebe a requisição com o caminho lógico da função;
        # o prefixo /functions/v1 pertence apenas ao gateway externo.
        path = "/oauth-token-broker"
        signature = sign(
            self._hmac_key,
            canonical_request("POST", path, timestamp, nonce, payload, "melimetrics-edge"),
        )
        response = await self._client.post(
            self._url,
            content=payload,
            headers={
                "content-type": "application/json",
                "x-meli-signature": signature,
                "x-meli-timestamp": timestamp,
                "x-meli-nonce": nonce,
                "x-meli-audience": "melimetrics-edge",
            },
        )
        try:
            result = response.json()
        except ValueError:
            result = {}
        if not isinstance(result, dict):
            result = {}
        source = result.get("credentialSource")
        code = result.get("code")
        upstream_code = result.get("upstreamCode")
        upstream_status = result.get("upstreamStatus")
        valid_source = isinstance(source, str) and source in ("reused", "refreshed")
        valid_code = isinstance(code, str) and code in BROKER_ERROR_CODES
        valid_upstream = isinstance(upstream_code, str) and re.fullmatch(
            r"[a-zA-Z_]{1,48}", upstream_code
        )
        log_sync_stage(
            "credential", response.status_code,
            credentialSource=source if valid_source else None,
            errorCode=code if valid_code else None,
            upstreamCode=upstream_code if valid_upstream else None,
            upstreamStatus=upstream_status if type(upstream_status) is int else None,
        )
        response.raise_for_status()
        token = result.get("accessToken")
        if not isinstance(token, str) or not token:
            raise RuntimeError("token_broker_invalid_response")
        return token
