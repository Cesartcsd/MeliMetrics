import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Protocol

import asyncpg

from .collection import SyncCheckpoint
from .models import DerivedJob, SyncJob
from .transformation import PersistencePage


class JobStore(Protocol):
    async def register_nonce(self, nonce_hash: str, purpose: str, expires_at: datetime) -> bool: ...
    async def claim(self, owner_id: str, lease_seconds: int) -> SyncJob | None: ...
    async def heartbeat(self, job: SyncJob, lease_seconds: int) -> bool: ...
    async def load_checkpoint(self, job: SyncJob) -> SyncCheckpoint | None: ...
    async def checkpoint(
        self,
        job: SyncJob,
        cursor: str,
        watermark: datetime | None,
        data_as_of: datetime | None,
        item_count: int,
        payload_digest: str,
    ) -> bool: ...
    async def persist_page(self, job: SyncJob, page: PersistencePage) -> bool: ...
    async def defer(self, job: SyncJob, error_code: str, delay_seconds: int) -> bool: ...
    async def finish(
        self, job: SyncJob, status: str, error_code: str | None = None,
        error_detail: str | None = None,
    ) -> bool: ...


def _job_from_row(row: Mapping[str, object] | None) -> SyncJob | None:
    if row is None:
        return None
    fields = SyncJob.model_fields
    return SyncJob.model_validate({key: value for key, value in row.items() if key in fields})


class AsyncpgJobStore:
    def __init__(self, dsn: str, *, assume_pipeline_role: bool = False) -> None:
        self._dsn = dsn
        self._assume_pipeline_role = assume_pipeline_role
        self._pool: asyncpg.Pool | None = None

    async def start(self) -> None:
        async def initialize(connection: asyncpg.Connection) -> None:
            if self._assume_pipeline_role:
                await connection.execute("set role melimetrics_pipeline")

        self._pool = await asyncpg.create_pool(
            self._dsn, min_size=1, max_size=1, command_timeout=45, init=initialize
        )
        async with self._pool.acquire() as connection:
            identity = await connection.fetchval("select current_user")
        if identity != "melimetrics_pipeline":
            await self.close()
            raise RuntimeError("pipeline_database_role_required")

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    @property
    def _connection_pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("pipeline_database_not_started")
        return self._pool

    async def register_nonce(self, nonce_hash: str, purpose: str, expires_at: datetime) -> bool:
        async with self._connection_pool.acquire() as connection:
            return bool(
                await connection.fetchval(
                    "select private.register_request_nonce($1, $2, $3)",
                    nonce_hash,
                    purpose,
                    expires_at,
                )
            )

    async def persist_page(self, job: SyncJob, page: PersistencePage) -> bool:
        assert job.owner_id is not None and job.fencing_token is not None
        function = {
            "listings": "persist_listing_page",
            "orders": "persist_order_page",
            "finance": "persist_finance_page",
            "inventory": "persist_inventory_page",
        }[page.domain]
        payload = page.model_dump(by_alias=True, mode="json", exclude={"payload_digest"})
        async with self._connection_pool.acquire() as connection:
            try:
                return bool(await connection.fetchval(
                    f"select public.{function}($1,$2,$3,$4,$5,$6,$7::jsonb,$8)",
                    job.id, job.owner_id, job.fencing_token, page.cursor,
                    page.watermark, page.data_as_of,
                    json.dumps(payload, separators=(",", ":")), page.payload_digest,
                ))
            except asyncpg.ForeignKeyViolationError as error:
                if page.domain == "finance":
                    from .meli import MeliApiError
                    raise MeliApiError("finance_order_not_ready", retryable=True) from error
                raise

    async def claim(self, owner_id: str, lease_seconds: int) -> SyncJob | None:
        async with self._connection_pool.acquire() as connection:
            row = await connection.fetchrow(
                "select * from public.claim_sync_job($1, $2)", owner_id, lease_seconds
            )
        return _job_from_row(row)

    async def heartbeat(self, job: SyncJob, lease_seconds: int) -> bool:
        assert job.owner_id is not None and job.fencing_token is not None
        async with self._connection_pool.acquire() as connection:
            return bool(
                await connection.fetchval(
                    "select public.heartbeat_sync_job($1, $2, $3, $4)",
                    job.id,
                    job.owner_id,
                    job.fencing_token,
                    lease_seconds,
                )
            )

    async def load_checkpoint(self, job: SyncJob) -> SyncCheckpoint | None:
        assert job.owner_id is not None and job.fencing_token is not None
        async with self._connection_pool.acquire() as connection:
            value = await connection.fetchval(
                "select public.read_pipeline_checkpoint($1, $2, $3)",
                job.id,
                job.owner_id,
                job.fencing_token,
            )
        if value is None:
            return None
        payload = json.loads(value) if isinstance(value, str) else value
        return SyncCheckpoint.model_validate(payload)

    async def checkpoint(
        self,
        job: SyncJob,
        cursor: str,
        watermark: datetime | None,
        data_as_of: datetime | None,
        item_count: int,
        payload_digest: str,
    ) -> bool:
        assert job.owner_id is not None and job.fencing_token is not None
        async with self._connection_pool.acquire() as connection:
            return bool(
                await connection.fetchval(
                    "select public.record_pipeline_page($1, $2, $3, $4, $5, $6, $7, $8)",
                    job.id,
                    job.owner_id,
                    job.fencing_token,
                    cursor,
                    watermark,
                    data_as_of,
                    item_count,
                    payload_digest,
                )
            )

    async def finish(
        self, job: SyncJob, status: str, error_code: str | None = None,
        error_detail: str | None = None,
    ) -> bool:
        assert job.owner_id is not None and job.fencing_token is not None
        async with self._connection_pool.acquire() as connection:
            return bool(
                await connection.fetchval(
                    (
                        "select public.pipeline_finish_sync_job("
                        "$1, $2, $3, $4::public.sync_job_status, $5, $6)"
                    ),
                    job.id,
                    job.owner_id,
                    job.fencing_token,
                    status,
                    error_code,
                    error_detail,
                )
            )

    async def defer(self, job: SyncJob, error_code: str, delay_seconds: int) -> bool:
        assert job.owner_id is not None and job.fencing_token is not None
        async with self._connection_pool.acquire() as connection:
            return bool(
                await connection.fetchval(
                    "select public.defer_sync_job($1, $2, $3, $4, $5)",
                    job.id,
                    job.owner_id,
                    job.fencing_token,
                    error_code,
                    delay_seconds,
                )
            )

    async def claim_derived(self, owner_id: str, lease_seconds: int) -> DerivedJob | None:
        async with self._connection_pool.acquire() as connection:
            value = await connection.fetchval(
                "select public.claim_progressive_recalc($1,$2)", owner_id, lease_seconds
            )
        if value is None:
            return None
        payload = json.loads(value) if isinstance(value, str) else value
        return DerivedJob.model_validate(payload)

    async def heartbeat_derived(
        self, job: DerivedJob, owner_id: str, lease_seconds: int
    ) -> bool:
        async with self._connection_pool.acquire() as connection:
            return bool(await connection.fetchval(
                "select public.heartbeat_progressive_recalc($1,$2,$3,$4)",
                job.id, owner_id, job.fencing_token, lease_seconds,
            ))

    async def advance_derived(self, job: DerivedJob, owner_id: str, stage: str) -> bool:
        async with self._connection_pool.acquire() as connection:
            return bool(await connection.fetchval(
                "select public.advance_progressive_recalc($1,$2,$3,$4)",
                job.id, owner_id, job.fencing_token, stage,
            ))

    async def publish_derived(self, job: DerivedJob, owner_id: str) -> dict[str, object]:
        async with self._connection_pool.acquire() as connection:
            value = await connection.fetchval(
                "select public.publish_progressive_recalc($1,$2,$3)",
                job.id, owner_id, job.fencing_token,
            )
        payload = json.loads(value) if isinstance(value, str) else value
        return dict(payload)

    async def fail_derived(
        self, job: DerivedJob, owner_id: str, error_code: str, retryable: bool
    ) -> bool:
        async with self._connection_pool.acquire() as connection:
            return bool(await connection.fetchval(
                "select public.fail_progressive_recalc($1,$2,$3,$4,$5)",
                job.id, owner_id, job.fencing_token, error_code, retryable,
            ))


def nonce_expiry(now: datetime, ttl_seconds: int = 900) -> datetime:
    return now + timedelta(seconds=ttl_seconds)
