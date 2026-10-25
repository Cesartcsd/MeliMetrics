from pydantic import Field

from .common import ExternalId, MeliApiModel, NonNegativeInt


class MeliUnavailableStockDetail(MeliApiModel):
    status: str = Field(min_length=1, max_length=120)
    quantity: NonNegativeInt


class MeliFulfillmentStock(MeliApiModel):
    inventory_id: ExternalId
    total: NonNegativeInt | None = None
    available_quantity: NonNegativeInt | None = None
    not_available_quantity: NonNegativeInt | None = None
    not_available_detail: list[MeliUnavailableStockDetail] | None = None
