from pydantic import Field, model_validator

from .common import (
    ExternalId,
    MeliApiModel,
    MeliDecimal,
    NonNegativeInt,
    UtcDateTime,
)


class MeliPaging(MeliApiModel):
    total: NonNegativeInt | None = None
    offset: NonNegativeInt | None = None
    limit: NonNegativeInt | None = None
    scroll_id: str | None = None


class MeliItemSearchPage(MeliApiModel):
    seller_id: ExternalId | None = None
    results: list[ExternalId]
    paging: MeliPaging | None = None
    scroll_id: str | None = None


class MeliAttribute(MeliApiModel):
    id: str = Field(min_length=1, max_length=120)
    name: str | None = None
    value_id: ExternalId | None = None
    value_name: str | None = None


class MeliVariation(MeliApiModel):
    id: ExternalId
    attribute_combinations: list[MeliAttribute] | None = None
    attributes: list[MeliAttribute] | None = None
    price: MeliDecimal | None = None
    available_quantity: NonNegativeInt | None = None
    sold_quantity: NonNegativeInt | None = None
    seller_custom_field: str | None = None
    catalog_product_id: ExternalId | None = None
    inventory_id: ExternalId | None = None
    user_product_id: ExternalId | None = None


class MeliItemShipping(MeliApiModel):
    logistic_type: str | None = None
    mode: str | None = None
    free_shipping: bool | None = None


class MeliItem(MeliApiModel):
    id: ExternalId
    title: str = Field(min_length=1, max_length=500)
    status: str = Field(min_length=1, max_length=100)
    site_id: str | None = None
    seller_id: ExternalId | None = None
    category_id: ExternalId | None = None
    price: MeliDecimal | None = None
    base_price: MeliDecimal | None = None
    original_price: MeliDecimal | None = None
    currency_id: str | None = None
    initial_quantity: NonNegativeInt | None = None
    available_quantity: NonNegativeInt | None = None
    sold_quantity: NonNegativeInt | None = None
    seller_custom_field: str | None = None
    catalog_product_id: ExternalId | None = None
    inventory_id: ExternalId | None = None
    user_product_id: ExternalId | None = None
    attributes: list[MeliAttribute] | None = None
    variations: list[MeliVariation] | None = None
    shipping: MeliItemShipping | None = None
    date_created: UtcDateTime | None = None
    last_updated: UtcDateTime | None = None


class MeliBulkError(MeliApiModel):
    code: str | None = None
    message: str | None = None


class MeliBulkItemResponse(MeliApiModel):
    id: ExternalId
    status_code: int = Field(ge=100, le=599)
    body: MeliItem | None = None
    error: MeliBulkError | None = None

    @model_validator(mode="after")
    def require_success_body(self) -> "MeliBulkItemResponse":
        if 200 <= self.status_code < 300 and self.body is None:
            raise ValueError("meli_bulk_success_body_required")
        return self
