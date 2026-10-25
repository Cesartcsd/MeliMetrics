from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Reconciliation = Literal["reconciled", "provisional", "incomplete"]


class PaymentObservation(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    order_id: str = Field(alias="orderId", min_length=1, max_length=120)
    source_id: str = Field(alias="sourceId", min_length=1, max_length=120)
    status: str = Field(min_length=1, max_length=80)
    amount: Decimal
    occurred_at: datetime = Field(alias="occurredAt")

    @field_validator("occurred_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("payment_timestamp_timezone_required")
        return value.astimezone(UTC)


class FinancialEntryObservation(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    order_id: str | None = Field(default=None, alias="orderId", max_length=120)
    source_id: str = Field(alias="sourceId", min_length=1, max_length=120)
    entry_type: str = Field(alias="entryType", min_length=1, max_length=80)
    amount: Decimal
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    occurred_at: datetime = Field(alias="occurredAt")
    reconciliation: Reconciliation = "incomplete"
    reversed_source_id: str | None = Field(default=None, alias="reversedSourceId")

    @field_validator("currency")
    @classmethod
    def currency_upper(cls, value: str) -> str:
        return value.upper()

    @field_validator("occurred_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("entry_timestamp_timezone_required")
        return value.astimezone(UTC)


class ShipmentObservation(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    order_id: str = Field(alias="orderId", min_length=1, max_length=120)
    shipment_id: str = Field(alias="shipmentId", min_length=1, max_length=120)
    source_id: str = Field(alias="sourceId", min_length=1, max_length=120)
    status: str = Field(min_length=1, max_length=80)
    shipped_at: datetime | None = Field(default=None, alias="shippedAt")
    delivered_at: datetime | None = Field(default=None, alias="deliveredAt")
    cost_amount: Decimal | None = Field(default=None, alias="costAmount", ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    reconciliation: Reconciliation = "incomplete"
