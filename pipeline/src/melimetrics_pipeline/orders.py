from datetime import UTC, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class OrderItemObservation(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    remote_line_id: str = Field(alias="lineId", min_length=1, max_length=120)
    quantity: Decimal = Field(gt=0)
    unit_amount: Decimal | None = Field(default=None, alias="unitAmount", ge=0)
    sku_external_id: str | None = Field(default=None, alias="skuId", max_length=120)
    listing_external_id: str | None = Field(default=None, alias="listingId", max_length=120)
    variation_external_id: str | None = Field(default=None, alias="variationId", max_length=120)

    @field_validator(
        "remote_line_id", "sku_external_id", "listing_external_id", "variation_external_id"
    )
    @classmethod
    def trim_ids(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class OrderObservation(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    remote_order_id: str = Field(alias="remoteId", min_length=1, max_length=120)
    status: str = Field(min_length=1, max_length=80)
    ordered_at: datetime = Field(alias="orderedAt")
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    gross_amount: Decimal | None = Field(default=None, alias="grossAmount", ge=0)
    observed_at: datetime = Field(alias="observedAt")
    items: list[OrderItemObservation] = Field(default_factory=list)

    @field_validator("remote_order_id", "status")
    @classmethod
    def trim_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("order_required_text_empty")
        return value

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str | None) -> str | None:
        return value.strip().upper() if value is not None else None

    @field_validator("ordered_at", "observed_at")
    @classmethod
    def normalize_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("order_timestamp_timezone_required")
        return value.astimezone(UTC)

    @field_validator("items")
    @classmethod
    def unique_lines(cls, value: list[OrderItemObservation]) -> list[OrderItemObservation]:
        ids = [item.remote_line_id for item in value]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate_order_line")
        return value
