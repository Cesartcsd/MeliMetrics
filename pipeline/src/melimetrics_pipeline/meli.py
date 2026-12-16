import asyncio
import json
import re
import secrets
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Protocol
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import SecretStr

from .broker import AccessTokenBroker, EdgeTokenBroker, SyntheticAccessTokenBroker
from .collection import MeliCollectedRecord, SyncCheckpoint
from .config import Settings
from .contracts import SyncDomain
from .logging import log_sync_stage
from .meli_models import MeliHttpResult
from .meli_models.common import JsonValue
from .models import Page

RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})
SYNC_DOMAINS: tuple[SyncDomain, ...] = ("orders", "finance", "inventory", "listings")


class MeliApiError(RuntimeError):
    def __init__(
        self,
        code: str,
        *,
        retryable: bool,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        upstream_code: str | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.upstream_code = upstream_code


class MeliProvider(Protocol):
    def pages(
        self,
        domain: SyncDomain,
        checkpoint: SyncCheckpoint | None,
        limit: int,
        organization_id: UUID,
        seller_account_id: UUID,
    ) -> AsyncIterator[Page]: ...


@dataclass(frozen=True)
class MeliReadContext:
    access_token: SecretStr
    external_seller_id: str
    organization_id: UUID
    seller_account_id: UUID
    data_as_of: datetime


class MeliDomainReader(Protocol):
    def pages(
        self,
        context: MeliReadContext,
        checkpoint: SyncCheckpoint | None,
        limit: int,
    ) -> AsyncIterator[Page]: ...


class MeliClient:
    def __init__(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        *,
        max_attempts: int = 3,
        max_backoff_seconds: float = 15.0,
        max_response_bytes: int = 5_000_000,
        timeout: httpx.Timeout | None = None,
    ) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("meli_base_url_invalid")
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._max_attempts = max_attempts
        self._max_backoff_seconds = max_backoff_seconds
        self._max_response_bytes = max_response_bytes
        self._timeout = timeout or httpx.Timeout(connect=5, read=20, write=5, pool=5)

    async def get_json(
        self,
        path: str,
        *,
        token: str,
        params: Mapping[str, str] | None = None,
    ) -> MeliHttpResult:
        self._validate_path(path)
        stage = {"/users/me": "identity", "/orders/search": "orders_search"}.get(path)
        for attempt in range(1, self._max_attempts + 1):
            try:
                async with self._client.stream(
                    "GET",
                    f"{self._base_url}{path}",
                    params=params,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    follow_redirects=False,
                    timeout=self._timeout,
                ) as response:
                    if stage is not None:
                        log_sync_stage(stage, response.status_code, endpoint=path, attempt=attempt)
                    retry_after = self._retry_after(response.headers.get("Retry-After"))
                    if 300 <= response.status_code < 400:
                        raise MeliApiError(
                            "meli_redirect_rejected",
                            retryable=False,
                            status_code=response.status_code,
                        )
                    if response.status_code == 401:
                        raise MeliApiError(
                            "meli_auth_required", retryable=False, status_code=response.status_code
                        )
                    if response.status_code in RETRYABLE_STATUS_CODES:
                        if attempt == self._max_attempts:
                            raise MeliApiError(
                                f"meli_http_{response.status_code}",
                                retryable=True,
                                status_code=response.status_code,
                                retry_after_seconds=retry_after,
                            )
                        await self._sleep(
                            retry_after if retry_after is not None else self._delay(attempt)
                        )
                        continue
                    if 400 <= response.status_code < 500:
                        upstream_code = await self._upstream_error_code(response)
                        raise MeliApiError(
                            f"meli_http_{response.status_code}",
                            retryable=False,
                            status_code=response.status_code,
                            upstream_code=upstream_code,
                        )
                    if response.status_code == 204:
                        raise MeliApiError(
                            "meli_empty_response", retryable=False, status_code=response.status_code
                        )
                    if response.status_code >= 500:
                        raise MeliApiError(
                            f"meli_http_{response.status_code}",
                            retryable=False,
                            status_code=response.status_code,
                        )
                    body = await self._read_limited(response)
                    try:
                        value: JsonValue = json.loads(body)
                    except (UnicodeDecodeError, json.JSONDecodeError) as error:
                        raise MeliApiError("meli_invalid_response", retryable=False) from error
                    if not isinstance(value, (dict, list)):
                        raise MeliApiError("meli_invalid_response", retryable=False)
                    content_missing = tuple(
                        field.strip()
                        for field in response.headers.get("X-Content-Missing", "").split(",")
                        if field.strip()
                    )
                    return MeliHttpResult(
                        data=value,
                        statusCode=response.status_code,
                        contentMissing=content_missing,
                        receivedAt=datetime.now(UTC),
                    )
            except httpx.TimeoutException as error:
                if attempt == self._max_attempts:
                    raise MeliApiError("meli_timeout", retryable=True) from error
                await self._sleep(self._delay(attempt))
        raise AssertionError("unreachable")

    async def _upstream_error_code(self, response: httpx.Response) -> str | None:
        try:
            payload = json.loads(await self._read_limited(response))
        except (MeliApiError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None

        candidates = [payload.get("code"), payload.get("error")]
        causes = payload.get("cause")
        if isinstance(causes, list):
            candidates.extend(
                cause.get("code") for cause in causes if isinstance(cause, dict)
            )
        for candidate in candidates:
            if not isinstance(candidate, str):
                continue
            normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", candidate).strip("_.-").upper()
            if normalized and len(normalized) <= 64:
                return normalized
        return None

    async def _read_limited(self, response: httpx.Response) -> bytes:
        content_length = response.headers.get("Content-Length")
        if (
            content_length
            and content_length.isdigit()
            and int(content_length) > self._max_response_bytes
        ):
            raise MeliApiError("meli_response_too_large", retryable=False)
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > self._max_response_bytes:
                raise MeliApiError("meli_response_too_large", retryable=False)
            chunks.append(chunk)
        return b"".join(chunks)

    def _validate_path(self, path: str) -> None:
        parsed = urlsplit(path)
        if not path.startswith("/") or path.startswith("//") or parsed.scheme or parsed.netloc:
            raise MeliApiError("meli_path_invalid", retryable=False)

    def _retry_after(self, value: str | None) -> float | None:
        if not value:
            return None
        try:
            seconds = float(value)
            return min(max(0.0, seconds), self._max_backoff_seconds)
        except ValueError:
            try:
                parsed = parsedate_to_datetime(value)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                seconds = (parsed.astimezone(UTC) - datetime.now(UTC)).total_seconds()
                return min(max(0.0, seconds), self._max_backoff_seconds)
            except (TypeError, ValueError, OverflowError):
                return None

    async def _sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    def _delay(self, attempt: int) -> float:
        delay = (2 ** (attempt - 1)) + secrets.SystemRandom().uniform(0, 0.25)
        return float(min(self._max_backoff_seconds, delay))


class RealMeliProvider:
    def __init__(
        self,
        client: MeliClient,
        broker: AccessTokenBroker,
        readers: Mapping[SyncDomain, MeliDomainReader],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._client = client
        self._broker = broker
        self._readers = dict(readers)
        self._clock = clock or (lambda: datetime.now(UTC))

    async def pages(
        self,
        domain: SyncDomain,
        checkpoint: SyncCheckpoint | None,
        limit: int,
        organization_id: UUID,
        seller_account_id: UUID,
    ) -> AsyncIterator[Page]:
        reader = self._readers.get(domain)
        if reader is None:
            raise MeliApiError("meli_domain_reader_not_configured", retryable=False)
        token = await self._broker.lease(organization_id, seller_account_id)
        identity_result = await self._client.get_json("/users/me", token=token)
        identity = identity_result.data
        if not isinstance(identity, dict):
            raise MeliApiError("meli_identity_invalid", retryable=False)
        raw_seller_id = identity.get("id")
        if isinstance(raw_seller_id, bool) or not isinstance(raw_seller_id, (str, int)):
            raise MeliApiError("meli_identity_invalid", retryable=False)
        external_seller_id = str(raw_seller_id).strip()
        if not external_seller_id:
            raise MeliApiError("meli_identity_invalid", retryable=False)
        context = MeliReadContext(
            access_token=SecretStr(token),
            external_seller_id=external_seller_id,
            organization_id=organization_id,
            seller_account_id=seller_account_id,
            data_as_of=self._clock(),
        )
        async for page in reader.pages(context, checkpoint, limit):
            yield page


class SyntheticMeliProvider:
    def __init__(self, broker: AccessTokenBroker | None = None, delay_seconds: float = 0) -> None:
        self._broker = broker or SyntheticAccessTokenBroker()
        self._delay_seconds = delay_seconds

    async def pages(
        self,
        domain: SyncDomain,
        checkpoint: SyncCheckpoint | None,
        limit: int,
        organization_id: UUID,
        seller_account_id: UUID,
    ) -> AsyncIterator[Page]:
        await self._broker.lease(organization_id, seller_account_id)
        if self._delay_seconds:
            await asyncio.sleep(self._delay_seconds)
        now = datetime.now(UTC)
        record: MeliCollectedRecord
        if domain == "listings":
            record = MeliCollectedRecord(
                kind="listing",
                payload={"id": "SYN-listings-001", "title": "Anúncio sintético",
                         "status": "active", "category_id": "MLB0000",
                         "seller_custom_field": "SYN-SKU-001",
                         "last_updated": now.isoformat(),
                         "variations": [{"id": "SYN-VAR-001",
                                         "seller_custom_field": "SYN-SKU-001",
                                         "attribute_combinations": [
                                             {"id": "COLOR", "value_name": "Azul"}
                                         ]}]},
                sourceEndpoint="/synthetic/items",
            )
        elif domain == "orders":
            record = MeliCollectedRecord(
                kind="order",
                payload={"id": "SYN-orders-001", "status": "paid",
                         "date_created": now.isoformat(), "date_last_updated": now.isoformat()},
                sourceEndpoint="/synthetic/orders",
            )
        elif domain == "finance":
            record = MeliCollectedRecord(
                kind="payment",
                payload={"id": "SYN-payment-001", "status": "approved",
                         "transaction_amount": "1.00", "date_created": now.isoformat()},
                sourceEndpoint="/synthetic/orders", parentExternalId="SYN-orders-001",
            )
        else:
            record = MeliCollectedRecord(
                kind="fulfillment_stock",
                payload={"inventory_id": "SYN-inventory-001", "total": 1,
                         "available_quantity": 1, "not_available_quantity": 0},
                sourceEndpoint="/synthetic/inventory",
            )
        yield Page(
            items=[record.model_dump(by_alias=True, mode="json")][:limit],
            cursor="synthetic-complete", watermark=now, data_as_of=now, terminal=True,
        )


def build_meli_provider(
    settings: Settings,
    *,
    http_client: httpx.AsyncClient | None = None,
    readers: Mapping[SyncDomain, MeliDomainReader] | None = None,
) -> MeliProvider:
    if settings.meli_provider == "synthetic":
        return SyntheticMeliProvider(delay_seconds=settings.synthetic_delay_seconds)
    if http_client is None or not settings.token_broker_url or not settings.internal_hmac_key:
        raise ValueError("real_meli_provider_not_configured")
    if readers is None:
        raise ValueError("real_meli_provider_readers_required")
    configured_readers = readers or {}
    if any(domain not in configured_readers for domain in SYNC_DOMAINS):
        raise ValueError("real_meli_provider_readers_required")
    client = MeliClient(
        http_client,
        settings.meli_base_url,
        max_attempts=settings.meli_max_attempts,
        max_backoff_seconds=settings.meli_max_backoff_seconds,
        max_response_bytes=settings.meli_max_response_bytes,
        timeout=httpx.Timeout(
            connect=settings.meli_connect_timeout_seconds,
            read=settings.meli_read_timeout_seconds,
            write=settings.meli_write_timeout_seconds,
            pool=settings.meli_pool_timeout_seconds,
        ),
    )
    broker = EdgeTokenBroker(
        http_client,
        settings.token_broker_url,
        settings.internal_hmac_key.get_secret_value(),
    )
    return RealMeliProvider(client, broker, configured_readers)
