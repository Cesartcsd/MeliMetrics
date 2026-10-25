from pydantic import Field

from .common import ExternalId, MeliApiModel, MeliDecimal, UtcDateTime


class MeliShipmentHistoryEntry(MeliApiModel):
    status: str = Field(min_length=1, max_length=100)
    substatus: str | None = None
    date: UtcDateTime


class MeliShipmentLeadTime(MeliApiModel):
    cost: MeliDecimal | None = None
    currency_id: str | None = None


class MeliShipmentOption(MeliApiModel):
    id: ExternalId | None = None
    name: str | None = None
    cost: MeliDecimal | None = None
    list_cost: MeliDecimal | None = None


class MeliShipmentLogistic(MeliApiModel):
    type: str | None = None
    mode: str | None = None


class MeliShipment(MeliApiModel):
    id: ExternalId
    status: str = Field(min_length=1, max_length=100)
    substatus: str | None = None
    type: str | None = None
    mode: str | None = None
    logistic_type: str | None = None
    date_created: UtcDateTime | None = None
    last_updated: UtcDateTime | None = None
    shipping_option: MeliShipmentOption | None = None
    lead_time: MeliShipmentLeadTime | None = None
    logistic: MeliShipmentLogistic | None = None
    status_history: list[MeliShipmentHistoryEntry] | None = None
