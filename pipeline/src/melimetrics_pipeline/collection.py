import base64
import json
import logging
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .contracts import SyncDomain
from .meli_models.common import JsonValue

RecordKind = Literal[
    "account_profile",
    "listing",
    "order",
    "payment",
    "shipment",
    "fulfillment_stock",
]
CursorKind = Literal[
    "listing_scan_v1",
    "orders_offset_v1",
    "finance_offset_v1",
    "inventory_scan_v1",
]


def _require_utc(value: datetime | None) -> datetime | None:
    if value is not None and (value.tzinfo is None or value.utcoffset() != timedelta(0)):
        raise ValueError("timestamp_must_be_utc")
    return value


class CollectionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class MeliCollectedRecord(CollectionModel):
    kind: RecordKind
    payload: dict[str, JsonValue]
    content_missing: tuple[str, ...] = Field(default=(), alias="contentMissing")
    source_endpoint: str = Field(alias="sourceEndpoint", min_length=1, max_length=160)
    parent_external_id: str | None = Field(default=None, alias="parentExternalId")


class MeliCollectedPage(CollectionModel):
    records: list[MeliCollectedRecord]
    cursor: str
    watermark: datetime | None = None
    data_as_of: datetime = Field(alias="dataAsOf")
    terminal: bool

    _watermark_utc = field_validator("watermark")(_require_utc)
    _data_as_of_utc = field_validator("data_as_of")(_require_utc)


class SyncCheckpoint(CollectionModel):
    domain: SyncDomain
    cursor: str | None = Field(default=None, max_length=4096)
    watermark: datetime | None = None
    data_as_of: datetime | None = Field(default=None, alias="dataAsOf")

    _watermark_utc = field_validator("watermark")(_require_utc)
    _data_as_of_utc = field_validator("data_as_of")(_require_utc)


class CollectionCursor(CollectionModel):
    version: Literal[1] = 1
    kind: CursorKind
    page: int = Field(default=0, ge=0)
    scroll_id: str | None = Field(default=None, alias="scrollId", max_length=2048)
    created_at: datetime = Field(alias="createdAt")
    window_from: datetime | None = Field(default=None, alias="windowFrom")
    window_to: datetime | None = Field(default=None, alias="windowTo")
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)
    phase: str | None = Field(default=None, max_length=40)

    _created_at_utc = field_validator("created_at")(_require_utc)
    _window_from_utc = field_validator("window_from")(_require_utc)
    _window_to_utc = field_validator("window_to")(_require_utc)


CURSOR_KINDS: Mapping[SyncDomain, CursorKind] = {
    "listings": "listing_scan_v1",
    "orders": "orders_offset_v1",
    "finance": "finance_offset_v1",
    "inventory": "inventory_scan_v1",
}


def encode_cursor(cursor: CollectionCursor) -> str:
    raw = cursor.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    if len(encoded) > 4096:
        raise ValueError("meli_cursor_too_large")
    return encoded


def decode_cursor(value: str, domain: SyncDomain) -> CollectionCursor:
    if not value or len(value) > 4096:
        raise ValueError("meli_checkpoint_invalid")
    try:
        padding = "=" * (-len(value) % 4)
        payload = base64.b64decode(value + padding, altchars=b"-_", validate=True)
        cursor = CollectionCursor.model_validate_json(payload)
    except (ValueError, json.JSONDecodeError) as error:
        raise ValueError("meli_checkpoint_invalid") from error
    if cursor.kind != CURSOR_KINDS[domain]:
        raise ValueError("meli_checkpoint_invalid")
    return cursor


def initial_window(
    data_as_of: datetime,
    watermark: datetime | None,
    *,
    backfill_days: int = 7,
    overlap_minutes: int = 10,
) -> tuple[datetime, datetime]:
    start = (
        watermark - timedelta(minutes=overlap_minutes)
        if watermark is not None
        else data_as_of - timedelta(days=backfill_days)
    )
    return start, data_as_of


def safe_endpoint(path: str) -> str:
    return path.split("?", 1)[0]


logger = logging.getLogger("melimetrics.pipeline.collection")
