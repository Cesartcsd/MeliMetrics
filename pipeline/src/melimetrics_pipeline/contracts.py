from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SyncJobStatus = Literal[
    "queued", "running", "retry_wait", "succeeded", "failed", "dead_letter", "cancelled"
]
SyncDomain = Literal["orders", "finance", "inventory", "listings"]
SyncReason = Literal[
    "initial_backfill", "scheduled", "webhook", "manual", "reconciliation", "retry"
]
ReconciliationStatus = Literal["reconciled", "provisional", "incomplete"]
FreshnessStatus = Literal["ok", "delayed", "error", "never_synced"]


class ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        serialize_by_alias=True,
    )


def _validate_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return value
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("timestamp_must_be_utc")
    return value


class DashboardFilters(ContractModel):
    organization_id: UUID = Field(alias="organizationId")
    seller_account_ids: list[UUID] = Field(alias="sellerAccountIds")
    from_date: date = Field(alias="from")
    to_date: date = Field(alias="to")
    timezone: Literal["America/Sao_Paulo"]

    @model_validator(mode="after")
    def validate_date_range(self) -> "DashboardFilters":
        if self.from_date > self.to_date:
            raise ValueError("invalid_date_range")
        return self


class DataFreshness(ContractModel):
    seller_account_id: UUID = Field(alias="sellerAccountId")
    domain: SyncDomain
    data_as_of: datetime | None = Field(alias="dataAsOf")
    last_success_at: datetime | None = Field(alias="lastSuccessAt")
    sync_status: FreshnessStatus = Field(alias="syncStatus")

    @field_validator("data_as_of", "last_success_at")
    @classmethod
    def validate_utc_timestamp(cls, value: datetime | None) -> datetime | None:
        return _validate_utc(value)


class SyncRequestResult(ContractModel):
    job_id: UUID = Field(alias="jobId")
    status: SyncJobStatus | Literal["already_queued"]
    accepted_at: datetime = Field(alias="acceptedAt")

    @field_validator("accepted_at")
    @classmethod
    def validate_utc_timestamp(cls, value: datetime) -> datetime:
        validated = _validate_utc(value)
        assert validated is not None
        return validated


class FinancialValue(ContractModel):
    amount: str
    currency: str = Field(min_length=3, max_length=3)
    reconciliation: ReconciliationStatus

    @field_validator("amount")
    @classmethod
    def validate_decimal_string(cls, value: str) -> str:
        try:
            decimal = Decimal(value)
        except InvalidOperation as error:
            raise ValueError("invalid_decimal") from error
        if not decimal.is_finite():
            raise ValueError("decimal_must_be_finite")
        exponent = decimal.as_tuple().exponent
        if not isinstance(exponent, int) or exponent < -6 or len(decimal.as_tuple().digits) > 20:
            raise ValueError("decimal_out_of_numeric_20_6_range")
        return value


class PaginatedResult(ContractModel):
    items: list[dict[str, object]]
    next_cursor: str | None = Field(alias="nextCursor")
    has_more: bool = Field(alias="hasMore")
    data_freshness: list[DataFreshness] = Field(alias="dataFreshness")


class ApiError(ContractModel):
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    retryable: bool
    request_id: str | None = Field(default=None, alias="requestId")


class FrontendContractEnvelope(ContractModel):
    data: dict[str, object] | None
    dataset_kind: Literal["synthetic_demo", "backend"] | None = Field(alias="datasetKind")
    reference_date: date | None = Field(alias="referenceDate")
    data_freshness: list[DataFreshness] = Field(default_factory=list, alias="dataFreshness")


class RecommendationContract(ContractModel):
    title: str
    impact: str
    cause: str
    evidence: str
    limitation: str | None = None
    priority: Literal["low", "medium", "high", "critical"]
    suggested_action: str = Field(alias="suggestedAction")
    executable: Literal[False]
    source: Literal["synthetic_demo", "backend"]
