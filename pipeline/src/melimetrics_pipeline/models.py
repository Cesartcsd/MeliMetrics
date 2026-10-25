from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .contracts import SyncDomain, SyncJobStatus


class SyncJob(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    organization_id: UUID
    seller_account_id: UUID
    domain: SyncDomain
    status: SyncJobStatus
    owner_id: str | None = None
    fencing_token: int | None = None
    execution_attempts: int = 0


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_jobs: int = Field(default=1, alias="maxJobs", ge=1, le=1)


class BatchResult(BaseModel):
    status: Literal["idle", "succeeded", "retry_wait", "failed", "cancelled"]
    job_id: UUID | None = Field(default=None, alias="jobId")
    processed_items: int = Field(default=0, alias="processedItems")
    error_code: str | None = Field(default=None, alias="errorCode")
    request_id: str = Field(alias="requestId")


class Page(BaseModel):
    items: list[dict[str, object]]
    cursor: str | None
    watermark: datetime | None
    data_as_of: datetime | None
    terminal: bool = False


class DerivedJob(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    organization_id: UUID = Field(alias="organizationId")
    seller_account_id: UUID = Field(alias="sellerAccountId")
    domain: Literal["finance", "operations", "alerts"]
    period_start: date = Field(alias="periodStart")
    period_end: date = Field(alias="periodEnd")
    stage: Literal["finance", "operations", "alerts", "publish", "done"]
    fencing_token: int = Field(alias="fencingToken")
    generation_id: UUID = Field(alias="generationId")
    source_data_as_of: datetime | None = Field(default=None, alias="sourceDataAsOf")


class DerivedResult(BaseModel):
    status: Literal["idle", "succeeded", "retry_wait", "failed", "cancelled"]
    job_id: UUID | None = Field(default=None, alias="jobId")
    generation_id: UUID | None = Field(default=None, alias="generationId")
    result_hash: str | None = Field(default=None, alias="resultHash")
    error_code: str | None = Field(default=None, alias="errorCode")
