from pydantic import Field

from .common import (
    ExternalId,
    MeliApiModel,
    MeliDecimal,
    PositiveInt,
    UtcDateTime,
)
from .listings import MeliAttribute, MeliPaging


class MeliOrderItemProduct(MeliApiModel):
    id: ExternalId
    title: str | None = None
    variation_id: ExternalId | None = None
    seller_sku: str | None = None
    variation_attributes: list[MeliAttribute] | None = None


class MeliOrderItem(MeliApiModel):
    item: MeliOrderItemProduct
    quantity: PositiveInt
    unit_price: MeliDecimal | None = None
    full_unit_price: MeliDecimal | None = None
    currency_id: str | None = None
    sale_fee: MeliDecimal | None = None


class MeliEmbeddedPayment(MeliApiModel):
    id: ExternalId
    status: str | None = None
    status_detail: str | None = None
    transaction_amount: MeliDecimal | None = None
    total_paid_amount: MeliDecimal | None = None
    shipping_cost: MeliDecimal | None = None
    currency_id: str | None = None
    date_created: UtcDateTime | None = None
    date_approved: UtcDateTime | None = None
    date_last_modified: UtcDateTime | None = None


class MeliOrderShippingReference(MeliApiModel):
    id: ExternalId | None = None


class MeliOrderTaxes(MeliApiModel):
    amount: MeliDecimal | None = None
    currency_id: str | None = None


class MeliCancelDetail(MeliApiModel):
    group: str | None = None
    code: str | None = None


class MeliOrder(MeliApiModel):
    id: ExternalId
    status: str = Field(min_length=1, max_length=100)
    date_created: UtcDateTime
    date_closed: UtcDateTime | None = None
    date_last_updated: UtcDateTime | None = None
    pack_id: ExternalId | None = None
    total_amount: MeliDecimal | None = None
    paid_amount: MeliDecimal | None = None
    currency_id: str | None = None
    order_items: list[MeliOrderItem] | None = None
    payments: list[MeliEmbeddedPayment] | None = None
    shipping: MeliOrderShippingReference | None = None
    taxes: MeliOrderTaxes | None = None
    cancel_detail: MeliCancelDetail | None = None
    tags: list[str] | None = None


class MeliOrderSearchPage(MeliApiModel):
    results: list[MeliOrder]
    paging: MeliPaging | None = None
