import base64
import hashlib
import json
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .collection import MeliCollectedRecord
from .contracts import SyncDomain
from .finance import FinancialEntryObservation, PaymentObservation, ShipmentObservation
from .listings import ListingObservation, ListingVariation, ScalarAttribute
from .meli import MeliApiError
from .meli_models import MeliFulfillmentStock, MeliItem, MeliOrder, MeliShipment, MeliUser
from .models import Page
from .orders import OrderItemObservation, OrderObservation

CONTRACT_VERSION: Literal["meli-persistence-v1"] = "meli-persistence-v1"


class PersistenceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class TransformationIssue(PersistenceModel):
    record_kind: str = Field(alias="recordKind")
    external_id: str | None = Field(default=None, alias="externalId")
    code: str
    field: str | None = None
    severity: Literal["warning", "retryable", "terminal"]
    retryable: bool


class AccountProfileObservation(PersistenceModel):
    external_seller_id: str = Field(alias="externalSellerId")
    nickname: str | None = None
    site_id: str | None = Field(default=None, alias="siteId")
    country_id: str | None = Field(default=None, alias="countryId")
    reputation: dict[str, object] | None = None
    observed_at: datetime = Field(alias="observedAt")


class ListingReference(PersistenceModel):
    listing_external_id: str = Field(alias="listingExternalId")
    variation_external_id: str | None = Field(default=None, alias="variationExternalId")
    seller_sku: str | None = Field(default=None, alias="sellerSku")
    inventory_id: str | None = Field(default=None, alias="inventoryId")
    user_product_id: str | None = Field(default=None, alias="userProductId")


class FulfillmentInventoryObservation(PersistenceModel):
    inventory_id: str = Field(alias="inventoryId")
    total: int | None = None
    available: int | None = None
    unavailable: int | None = None
    unavailable_detail: list[dict[str, object]] = Field(
        default_factory=list, alias="unavailableDetail"
    )
    observed_at: datetime = Field(alias="observedAt")


class PersistencePage(PersistenceModel):
    version: Literal["meli-persistence-v1"] = CONTRACT_VERSION
    domain: SyncDomain
    cursor: str
    watermark: datetime | None
    data_as_of: datetime = Field(alias="dataAsOf")
    terminal: bool
    issues: list[TransformationIssue] = Field(default_factory=list)
    payload_digest: str = Field(default="", alias="payloadDigest")

    def canonical_payload(self) -> dict[str, object]:
        return self.model_dump(by_alias=True, mode="json", exclude={"payload_digest"})

    def with_digest(self) -> "PersistencePage":
        encoded = json.dumps(
            self.canonical_payload(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        digest = base64.urlsafe_b64encode(hashlib.sha256(encoded).digest()).decode().rstrip("=")
        return self.model_copy(update={"payload_digest": digest})


class ListingPersistencePage(PersistencePage):
    domain: Literal["listings"] = "listings"
    profile: AccountProfileObservation | None = None
    listings: list[ListingObservation] = Field(default_factory=list)
    references: list[ListingReference] = Field(default_factory=list)


class OrderPersistencePage(PersistencePage):
    domain: Literal["orders"] = "orders"
    orders: list[OrderObservation] = Field(default_factory=list)


class FinancePersistencePage(PersistencePage):
    domain: Literal["finance"] = "finance"
    payments: list[PaymentObservation] = Field(default_factory=list)
    entries: list[FinancialEntryObservation] = Field(default_factory=list)
    shipments: list[ShipmentObservation] = Field(default_factory=list)


class InventoryPersistencePage(PersistencePage):
    domain: Literal["inventory"] = "inventory"
    snapshots: list[FulfillmentInventoryObservation] = Field(default_factory=list)


AnyPersistencePage = (
    ListingPersistencePage
    | OrderPersistencePage
    | FinancePersistencePage
    | InventoryPersistencePage
)


class MeliPageTransformer(Protocol):
    def transform(
        self, domain: SyncDomain, page: Page, organization_id: UUID, seller_account_id: UUID
    ) -> PersistencePage: ...


class DefaultMeliPageTransformer:
    def transform(
        self, domain: SyncDomain, page: Page, organization_id: UUID, seller_account_id: UUID
    ) -> PersistencePage:
        del organization_id, seller_account_id
        if page.cursor is None or page.data_as_of is None:
            raise MeliApiError("persistence_page_metadata_invalid", retryable=False)
        try:
            records = [MeliCollectedRecord.model_validate(item) for item in page.items]
            result: PersistencePage
            if domain == "listings":
                result = self._listings(records, page)
            elif domain == "orders":
                result = self._orders(records, page)
            elif domain == "finance":
                result = self._finance(records, page)
            else:
                result = self._inventory(records, page)
        except ValidationError as error:
            raise MeliApiError(f"{domain}_payload_invalid", retryable=False) from error
        return result.with_digest()

    def _base(self, domain: SyncDomain, page: Page) -> dict[str, Any]:
        assert page.cursor is not None and page.data_as_of is not None
        return {"domain": domain, "cursor": page.cursor, "watermark": page.watermark,
                "dataAsOf": page.data_as_of, "terminal": page.terminal}

    def _listings(self, records: list[MeliCollectedRecord], page: Page) -> ListingPersistencePage:
        assert page.data_as_of is not None
        profile = None
        listings: list[ListingObservation] = []
        references: list[ListingReference] = []
        seen: dict[str, str] = {}
        for record in records:
            if record.kind == "account_profile":
                user = MeliUser.model_validate(record.payload)
                profile = AccountProfileObservation(
                    externalSellerId=user.id, nickname=user.nickname, siteId=user.site_id,
                    countryId=user.country_id,
                    reputation=(
                        user.seller_reputation.model_dump(mode="json")
                        if user.seller_reputation
                        else None
                    ),
                    observedAt=page.data_as_of,
                )
                continue
            if record.kind != "listing":
                self._wrong_kind("listings", record.kind)
            item = MeliItem.model_validate(record.payload)
            observed = item.last_updated or page.data_as_of
            variations = []
            if item.variations:
                for variation in item.variations:
                    attributes: dict[str, ScalarAttribute] = {
                        a.id: a.value_name for a in (variation.attribute_combinations or [])
                    }
                    variations.append(
                        ListingVariation(externalId=variation.id, attributes=attributes)
                    )
                    references.append(ListingReference(
                        listingExternalId=item.id, variationExternalId=variation.id,
                        sellerSku=variation.seller_custom_field, inventoryId=variation.inventory_id,
                        userProductId=variation.user_product_id,
                    ))
            else:
                references.append(ListingReference(
                    listingExternalId=item.id, sellerSku=item.seller_custom_field,
                    inventoryId=item.inventory_id, userProductId=item.user_product_id,
                ))
            listing = ListingObservation(externalId=item.id, title=item.title, status=item.status,
                                         categoryId=item.category_id, observedAt=observed,
                                         variations=variations)
            self._deduplicate(seen, item.id, listing.model_dump_json(by_alias=True))
            if item.id not in {x.external_id for x in listings}:
                listings.append(listing)
        return ListingPersistencePage(**self._base("listings", page), profile=profile,
                                      listings=listings, references=references)

    def _orders(self, records: list[MeliCollectedRecord], page: Page) -> OrderPersistencePage:
        assert page.data_as_of is not None
        orders: list[OrderObservation] = []
        seen: dict[str, str] = {}
        for record in records:
            if record.kind != "order":
                self._wrong_kind("orders", record.kind)
            source = MeliOrder.model_validate(record.payload)
            items = [OrderItemObservation(
                lineId=f"{item.item.id}:{item.item.variation_id or '-'}:{index}",
                quantity=Decimal(item.quantity), unitAmount=item.unit_price,
                listingId=item.item.id, variationId=item.item.variation_id,
            ) for index, item in enumerate(source.order_items or [])]
            order = OrderObservation(remoteId=source.id, status=source.status,
                                     orderedAt=source.date_created,
                                     observedAt=source.date_last_updated or page.data_as_of,
                                     currency=source.currency_id, grossAmount=source.total_amount,
                                     items=items)
            self._deduplicate(seen, source.id, order.model_dump_json(by_alias=True))
            if source.id not in {x.remote_order_id for x in orders}:
                orders.append(order)
        return OrderPersistencePage(**self._base("orders", page), orders=orders)

    def _finance(self, records: list[MeliCollectedRecord], page: Page) -> FinancePersistencePage:
        assert page.data_as_of is not None
        payments: list[PaymentObservation] = []
        entries: list[FinancialEntryObservation] = []
        shipments: list[ShipmentObservation] = []
        issues: list[TransformationIssue] = []
        for record in records:
            if record.kind == "payment":
                from .meli_models.orders import MeliEmbeddedPayment
                payment = MeliEmbeddedPayment.model_validate(record.payload)
                occurred = payment.date_created or payment.date_last_modified
                if (
                    payment.transaction_amount is None
                    or occurred is None
                    or not record.parent_external_id
                    or not payment.status
                ):
                    issues.append(
                        TransformationIssue(
                            recordKind="payment",
                            externalId=payment.id,
                            code="payment_incomplete",
                            severity="warning",
                            retryable=False,
                        )
                    )
                    continue
                payments.append(PaymentObservation(orderId=record.parent_external_id,
                    sourceId=payment.id, status=payment.status,
                    amount=payment.transaction_amount, occurredAt=occurred))
            elif record.kind == "shipment":
                shipment = MeliShipment.model_validate(record.payload)
                order_id = record.parent_external_id
                if not order_id:
                    self._wrong_kind("finance", "shipment_without_order")
                    raise AssertionError("unreachable")
                history = {entry.status: entry.date for entry in shipment.status_history or []}
                shipments.append(ShipmentObservation(orderId=order_id,
                    shipmentId=shipment.id, sourceId=shipment.id, status=shipment.status,
                    shippedAt=history.get("shipped"), deliveredAt=history.get("delivered"),
                    costAmount=None, currency=None, reconciliation="incomplete"))
            elif record.kind == "order":
                order = MeliOrder.model_validate(record.payload)
                for index, item in enumerate(order.order_items or []):
                    if item.sale_fee is None:
                        continue
                    currency = item.currency_id or order.currency_id
                    if currency is None:
                        issues.append(
                            TransformationIssue(
                                recordKind="financial_entry",
                                externalId=order.id,
                                code="commission_currency_missing",
                                field="currency_id",
                                severity="warning",
                                retryable=False,
                            )
                        )
                        continue
                    entries.append(
                        FinancialEntryObservation(
                            orderId=order.id,
                            sourceId=(
                                f"{order.id}:{item.item.id}:"
                                f"{item.item.variation_id or '-'}:{index}:commission"
                            ),
                            entryType="commission",
                            amount=item.sale_fee,
                            currency=currency,
                            occurredAt=order.date_created,
                            reconciliation="provisional",
                        )
                    )
            else:
                self._wrong_kind("finance", record.kind)
        return FinancePersistencePage(**self._base("finance", page), payments=payments,
                                      entries=entries, shipments=shipments, issues=issues)

    def _inventory(
        self, records: list[MeliCollectedRecord], page: Page
    ) -> InventoryPersistencePage:
        assert page.data_as_of is not None
        snapshots = []
        for record in records:
            if record.kind != "fulfillment_stock":
                self._wrong_kind("inventory", record.kind)
            stock = MeliFulfillmentStock.model_validate(record.payload)
            snapshots.append(FulfillmentInventoryObservation(
                inventoryId=stock.inventory_id, total=stock.total,
                available=stock.available_quantity, unavailable=stock.not_available_quantity,
                unavailableDetail=[
                    x.model_dump(mode="json") for x in stock.not_available_detail or []
                ],
                observedAt=page.data_as_of,
            ))
        return InventoryPersistencePage(**self._base("inventory", page), snapshots=snapshots)

    @staticmethod
    def _wrong_kind(domain: str, kind: str) -> None:
        raise MeliApiError(f"{domain}_record_kind_invalid", retryable=False)

    @staticmethod
    def _deduplicate(seen: dict[str, str], identity: str, payload: str) -> None:
        previous = seen.get(identity)
        if previous is not None and previous != payload:
            raise MeliApiError("persistence_record_conflict", retryable=False)
        seen[identity] = payload
