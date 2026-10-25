import asyncio
import logging
from collections.abc import AsyncIterator, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import TypeVar, cast

from pydantic import BaseModel, ValidationError

from .collection import (
    CURSOR_KINDS,
    CollectionCursor,
    MeliCollectedPage,
    MeliCollectedRecord,
    SyncCheckpoint,
    decode_cursor,
    encode_cursor,
    initial_window,
)
from .contracts import SyncDomain
from .meli import MeliApiError, MeliClient, MeliDomainReader, MeliReadContext
from .meli_models import (
    MeliBulkItemResponse,
    MeliFulfillmentStock,
    MeliItem,
    MeliItemSearchPage,
    MeliOrder,
    MeliOrderSearchPage,
    MeliShipment,
    MeliUser,
)
from .meli_models.common import JsonValue, MeliHttpResult
from .models import Page

LOGGER = logging.getLogger("melimetrics.pipeline.collection")
ModelT = TypeVar("ModelT", bound=BaseModel)


def _payload(model: object) -> dict[str, JsonValue]:
    dumped = model.model_dump(by_alias=True, mode="json")  # type: ignore[attr-defined]
    return cast(dict[str, JsonValue], dumped)


def _page(value: MeliCollectedPage) -> Page:
    return Page(
        items=[record.model_dump(by_alias=True, mode="json") for record in value.records],
        cursor=value.cursor,
        watermark=value.watermark,
        data_as_of=value.data_as_of,
        terminal=value.terminal,
    )


def _utc_parameter(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _chunks(values: list[str], size: int) -> Iterable[list[str]]:
    for index in range(0, len(values), size):
        yield values[index : index + size]


class BaseReader:
    domain: SyncDomain

    def __init__(
        self,
        client: MeliClient,
        *,
        concurrency: int = 4,
        backfill_days: int = 7,
        overlap_minutes: int = 10,
    ) -> None:
        if not 1 <= concurrency <= 8:
            raise ValueError("meli_collection_concurrency_invalid")
        self._client = client
        self._semaphore = asyncio.Semaphore(concurrency)
        self._backfill_days = backfill_days
        self._overlap_minutes = overlap_minutes

    def _cursor(self, checkpoint: SyncCheckpoint | None) -> CollectionCursor | None:
        if checkpoint is None:
            return None
        if checkpoint.domain != self.domain:
            raise MeliApiError("meli_checkpoint_invalid", retryable=False)
        if checkpoint.cursor is None:
            return None
        try:
            return decode_cursor(checkpoint.cursor, self.domain)
        except ValueError as error:
            raise MeliApiError("meli_checkpoint_invalid", retryable=False) from error

    async def _get(
        self, context: MeliReadContext, path: str, params: dict[str, str] | None = None
    ) -> MeliHttpResult:
        async with self._semaphore:
            return await self._client.get_json(
                path,
                token=context.access_token.get_secret_value(),
                params=params,
            )

    @staticmethod
    def _validate(type_: type[ModelT], data: object, code: str) -> ModelT:
        try:
            return type_.model_validate(data)
        except ValidationError as error:
            raise MeliApiError(code, retryable=False) from error


class ListingsReader(BaseReader):
    domain: SyncDomain = "listings"

    async def pages(
        self, context: MeliReadContext, checkpoint: SyncCheckpoint | None, limit: int
    ) -> AsyncIterator[Page]:
        cursor = self._cursor(checkpoint)
        if cursor is not None and (
            cursor.phase == "complete"
            or context.data_as_of - cursor.created_at > timedelta(minutes=5)
        ):
            LOGGER.warning("meli_scroll_restarted", extra={"event": {"domain": self.domain}})
            cursor = None
        seen: set[str] = set()
        profile = await self._get(context, f"/users/{context.external_seller_id}")
        user = self._validate(MeliUser, profile.data, "meli_user_payload_invalid")
        include_profile = cursor is None or cursor.page == 0
        restarted = False
        while True:
            params = {"search_type": "scan", "limit": str(min(limit, 100))}
            if cursor is not None and cursor.scroll_id:
                params["scroll_id"] = cursor.scroll_id
            try:
                result = await self._get(
                    context,
                    f"/users/{context.external_seller_id}/items/search",
                    params,
                )
            except MeliApiError as error:
                if error.status_code == 400 and cursor is not None and not restarted:
                    LOGGER.warning(
                        "meli_scroll_restarted", extra={"event": {"domain": self.domain}}
                    )
                    cursor = None
                    restarted = True
                    continue
                raise
            search = self._validate(
                MeliItemSearchPage, result.data, "meli_listing_search_payload_invalid"
            )
            records: list[MeliCollectedRecord] = []
            if include_profile:
                records.append(
                    MeliCollectedRecord(
                        kind="account_profile",
                        payload=_payload(user),
                        contentMissing=profile.content_missing,
                        sourceEndpoint="/users/{seller_id}",
                    )
                )
                include_profile = False
            details = await self._item_details(context, search.results)
            watermark: datetime | None = None
            for item, missing in details:
                records.append(
                    MeliCollectedRecord(
                        kind="listing",
                        payload=_payload(item),
                        contentMissing=missing,
                        sourceEndpoint="/items/bulk",
                    )
                )
                if item.last_updated and (watermark is None or item.last_updated > watermark):
                    watermark = item.last_updated
            terminal = not search.results or search.scroll_id is None
            next_cursor = CollectionCursor(
                kind=CURSOR_KINDS[self.domain],
                page=(cursor.page + 1 if cursor else 1),
                scrollId=search.scroll_id,
                createdAt=context.data_as_of,
                limit=min(limit, 100),
                phase="complete" if terminal else "scan",
            )
            encoded = encode_cursor(next_cursor)
            if encoded in seen:
                raise MeliApiError("meli_cursor_loop", retryable=False)
            seen.add(encoded)
            yield _page(
                MeliCollectedPage(
                    records=records,
                    cursor=encoded,
                    watermark=watermark,
                    dataAsOf=context.data_as_of,
                    terminal=terminal,
                )
            )
            if terminal:
                return
            cursor = next_cursor

    async def _item_details(
        self, context: MeliReadContext, item_ids: list[str]
    ) -> list[tuple[MeliItem, tuple[str, ...]]]:
        async def fetch(ids: list[str]) -> list[tuple[MeliItem, tuple[str, ...]]]:
            result = await self._get(context, "/items/bulk", {"ids": ",".join(ids)})
            if not isinstance(result.data, list):
                raise MeliApiError("meli_listing_bulk_payload_invalid", retryable=False)
            output: list[tuple[MeliItem, tuple[str, ...]]] = []
            for raw in result.data:
                entry = self._validate(
                    MeliBulkItemResponse, raw, "meli_listing_bulk_payload_invalid"
                )
                if entry.status_code == 404:
                    continue
                if entry.status_code >= 500 or entry.status_code == 429:
                    raise MeliApiError(
                        f"meli_http_{entry.status_code}",
                        retryable=True,
                        status_code=entry.status_code,
                    )
                if entry.body is None:
                    raise MeliApiError("meli_listing_bulk_item_invalid", retryable=False)
                output.append((entry.body, result.content_missing))
            return output

        groups = list(_chunks(item_ids, 20))
        results = await asyncio.gather(*(fetch(group) for group in groups))
        return [item for group in results for item in group]


class OrdersReader(BaseReader):
    domain: SyncDomain = "orders"

    async def pages(
        self, context: MeliReadContext, checkpoint: SyncCheckpoint | None, limit: int
    ) -> AsyncIterator[Page]:
        async for page, _ in self._order_pages(context, checkpoint, limit):
            yield page

    async def _order_pages(
        self, context: MeliReadContext, checkpoint: SyncCheckpoint | None, limit: int
    ) -> AsyncIterator[tuple[Page, list[MeliOrder]]]:
        cursor = self._cursor(checkpoint)
        if cursor is not None and cursor.phase == "complete":
            cursor = None
        if cursor is None:
            start, end = initial_window(
                context.data_as_of,
                checkpoint.watermark if checkpoint else None,
                backfill_days=self._backfill_days,
                overlap_minutes=self._overlap_minutes,
            )
            cursor = CollectionCursor(
                kind=CURSOR_KINDS[self.domain],
                createdAt=context.data_as_of,
                windowFrom=start,
                windowTo=end,
                limit=min(limit, 50),
            )
        assert cursor.window_from is not None and cursor.window_to is not None
        seen: set[str] = set()
        while True:
            result = await self._get(
                context,
                "/orders/search",
                {
                    "seller": context.external_seller_id,
                    "order.date_last_updated.from": _utc_parameter(cursor.window_from),
                    "order.date_last_updated.to": _utc_parameter(cursor.window_to),
                    "sort": "date_asc",
                    "offset": str(cursor.offset),
                    "limit": str(cursor.limit),
                },
            )
            search = self._validate(MeliOrderSearchPage, result.data, "meli_order_payload_invalid")
            records = [
                MeliCollectedRecord(
                    kind="order",
                    payload=_payload(order),
                    contentMissing=result.content_missing,
                    sourceEndpoint="/orders/search",
                )
                for order in search.results
            ]
            timestamps = [
                order.date_last_updated
                for order in search.results
                if order.date_last_updated
            ]
            watermark = max(timestamps) if timestamps else None
            terminal = len(search.results) < cursor.limit
            next_cursor = cursor.model_copy(
                update={
                    "page": cursor.page + 1,
                    "offset": cursor.offset + len(search.results),
                    "phase": "complete" if terminal else "scan",
                }
            )
            encoded = encode_cursor(next_cursor)
            if encoded in seen:
                raise MeliApiError("meli_cursor_loop", retryable=False)
            seen.add(encoded)
            page = _page(
                MeliCollectedPage(
                    records=records,
                    cursor=encoded,
                    watermark=watermark,
                    dataAsOf=context.data_as_of,
                    terminal=terminal,
                )
            )
            yield page, search.results
            if terminal:
                return
            cursor = next_cursor


class FinanceReader(OrdersReader):
    domain: SyncDomain = "finance"

    async def pages(
        self, context: MeliReadContext, checkpoint: SyncCheckpoint | None, limit: int
    ) -> AsyncIterator[Page]:
        async for order_page, orders in self._order_pages(context, checkpoint, limit):
            records: list[MeliCollectedRecord] = []
            for order in orders:
                records.append(
                    MeliCollectedRecord(
                        kind="order",
                        payload=_payload(order),
                        sourceEndpoint="/orders/search",
                    )
                )
                for payment in order.payments or []:
                    records.append(
                        MeliCollectedRecord(
                            kind="payment",
                            payload=_payload(payment),
                            sourceEndpoint="/orders/search",
                            parentExternalId=order.id,
                        )
                    )
            shipment_orders: dict[str, set[str]] = {}
            for order in orders:
                if order.shipping and order.shipping.id:
                    shipment_orders.setdefault(order.shipping.id, set()).add(order.id)
            shipments = await asyncio.gather(
                *(self._shipment(context, shipment_id) for shipment_id in sorted(shipment_orders))
            )
            for shipment in shipments:
                shipment_id = str(shipment.payload["id"])
                for order_id in shipment_orders[shipment_id]:
                    records.append(shipment.model_copy(update={"parent_external_id": order_id}))
            yield Page(
                items=[record.model_dump(by_alias=True, mode="json") for record in records],
                cursor=order_page.cursor,
                watermark=order_page.watermark,
                data_as_of=order_page.data_as_of,
                terminal=order_page.terminal,
            )

    async def _shipment(
        self, context: MeliReadContext, shipment_id: str
    ) -> MeliCollectedRecord:
        result = await self._get(context, f"/shipments/{shipment_id}")
        shipment = self._validate(MeliShipment, result.data, "meli_shipment_payload_invalid")
        return MeliCollectedRecord(
            kind="shipment",
            payload=_payload(shipment),
            contentMissing=result.content_missing,
            sourceEndpoint="/shipments/{shipment_id}",
        )


class InventoryReader(ListingsReader):
    domain: SyncDomain = "inventory"

    async def pages(
        self, context: MeliReadContext, checkpoint: SyncCheckpoint | None, limit: int
    ) -> AsyncIterator[Page]:
        cursor = self._cursor(checkpoint)
        if cursor is not None and (
            cursor.phase == "complete"
            or context.data_as_of - cursor.created_at > timedelta(minutes=5)
        ):
            LOGGER.warning("meli_scroll_restarted", extra={"event": {"domain": self.domain}})
            cursor = None
        seen: set[str] = set()
        restarted = False
        while True:
            params = {"search_type": "scan", "limit": str(min(limit, 100))}
            if cursor and cursor.scroll_id:
                params["scroll_id"] = cursor.scroll_id
            try:
                result = await self._get(
                    context, f"/users/{context.external_seller_id}/items/search", params
                )
            except MeliApiError as error:
                if error.status_code == 400 and cursor is not None and not restarted:
                    LOGGER.warning(
                        "meli_scroll_restarted", extra={"event": {"domain": self.domain}}
                    )
                    cursor = None
                    restarted = True
                    continue
                raise
            search = self._validate(
                MeliItemSearchPage, result.data, "meli_inventory_search_payload_invalid"
            )
            details = await self._item_details(context, search.results)
            inventory_ids = sorted({item.inventory_id for item, _ in details if item.inventory_id})
            records = await asyncio.gather(
                *(self._stock(context, inventory_id) for inventory_id in inventory_ids)
            )
            terminal = not search.results or search.scroll_id is None
            next_cursor = CollectionCursor(
                kind=CURSOR_KINDS[self.domain],
                page=(cursor.page + 1 if cursor else 1),
                scrollId=search.scroll_id,
                createdAt=context.data_as_of,
                limit=min(limit, 100),
                phase="complete" if terminal else "scan",
            )
            encoded = encode_cursor(next_cursor)
            if encoded in seen:
                raise MeliApiError("meli_cursor_loop", retryable=False)
            seen.add(encoded)
            yield _page(
                MeliCollectedPage(
                    records=list(records),
                    cursor=encoded,
                    watermark=context.data_as_of,
                    dataAsOf=context.data_as_of,
                    terminal=terminal,
                )
            )
            if terminal:
                return
            cursor = next_cursor

    async def _stock(
        self, context: MeliReadContext, inventory_id: str
    ) -> MeliCollectedRecord:
        result = await self._get(context, f"/inventories/{inventory_id}/stock/fulfillment")
        stock = self._validate(
            MeliFulfillmentStock, result.data, "meli_inventory_payload_invalid"
        )
        return MeliCollectedRecord(
            kind="fulfillment_stock",
            payload=_payload(stock),
            contentMissing=result.content_missing,
            sourceEndpoint="/inventories/{inventory_id}/stock/fulfillment",
        )


def build_domain_readers(
    client: MeliClient, concurrency: int = 4
) -> Mapping[SyncDomain, MeliDomainReader]:
    return {
        "listings": ListingsReader(client, concurrency=concurrency),
        "orders": OrdersReader(client, concurrency=concurrency),
        "finance": FinanceReader(client, concurrency=concurrency),
        "inventory": InventoryReader(client, concurrency=concurrency),
    }
