from collections.abc import Iterable, Iterator
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

type ScalarAttribute = str | int | float | bool | None


class ListingVariation(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    external_id: str = Field(alias="externalId", min_length=1, max_length=120)
    attributes: dict[str, ScalarAttribute] = Field(default_factory=dict)

    @field_validator("external_id")
    @classmethod
    def normalize_external_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("external_variation_id_required")
        return normalized

    @field_validator("attributes")
    @classmethod
    def reject_sensitive_attributes(
        cls, value: dict[str, ScalarAttribute]
    ) -> dict[str, ScalarAttribute]:
        forbidden = ("token", "secret", "password", "authorization", "cookie")
        for key in value:
            normalized = key.strip().lower()
            if not normalized or any(fragment in normalized for fragment in forbidden):
                raise ValueError("listing_attribute_key_not_allowed")
        return value


class ListingObservation(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    external_id: str = Field(alias="externalId", min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=500)
    status: str = Field(min_length=1, max_length=100)
    category_id: str | None = Field(default=None, alias="categoryId", max_length=120)
    observed_at: datetime = Field(alias="observedAt")
    variations: list[ListingVariation] = Field(default_factory=list)

    @field_validator("external_id", "title", "status")
    @classmethod
    def trim_required_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("listing_required_text_empty")
        return normalized

    @field_validator("category_id")
    @classmethod
    def trim_optional_text(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None

    @field_validator("observed_at")
    @classmethod
    def require_utc_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("listing_observed_at_timezone_required")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def require_unique_variations(self) -> "ListingObservation":
        variation_ids = [variation.external_id for variation in self.variations]
        if len(variation_ids) != len(set(variation_ids)):
            raise ValueError("duplicate_listing_variation")
        return self


def listing_batches(
    observations: Iterable[ListingObservation], batch_size: int
) -> Iterator[list[ListingObservation]]:
    if not 1 <= batch_size <= 1000:
        raise ValueError("listing_batch_size_out_of_range")
    batch: list[ListingObservation] = []
    for observation in observations:
        batch.append(observation)
        if len(batch) == batch_size:
            yield batch
            batch = []
    if batch:
        yield batch
