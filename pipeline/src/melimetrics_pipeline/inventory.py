from datetime import UTC, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class InventoryObservation(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    sku_external_id: str = Field(alias="skuId", min_length=1, max_length=120)
    logistics_origin: str = Field(alias="logisticsOrigin", min_length=1, max_length=80)
    quantity: Decimal = Field(ge=0)
    observed_at: datetime = Field(alias="observedAt")
    source_system: str = Field(default="meli", alias="sourceSystem", min_length=1, max_length=50)

    @field_validator("sku_external_id", "logistics_origin", "source_system")
    @classmethod
    def trim_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("inventory_required_text_empty")
        return value

    @field_validator("observed_at")
    @classmethod
    def normalize_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("inventory_timestamp_timezone_required")
        return value.astimezone(UTC)
