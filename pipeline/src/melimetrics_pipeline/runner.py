import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from .db import JobStore
from .logging import sync_log_context
from .meli import MeliApiError, MeliProvider
from .models import BatchResult, Page, SyncJob
from .transformation import DefaultMeliPageTransformer, MeliPageTransformer


@dataclass(frozen=True)
class RunnerLimits:
    lease_seconds: int
    heartbeat_seconds: int
    deadline_seconds: int
    max_items: int


class BatchRunner:
    def __init__(
        self, store: JobStore, provider: MeliProvider, limits: RunnerLimits,
        transformer: MeliPageTransformer | None = None,
    ) -> None:
        self._store = store
        self._provider = provider
        self._limits = limits
        self._transformer = transformer or DefaultMeliPageTransformer()
        self._logger = logging.getLogger("melimetrics.pipeline")
        self._accepting = True
        self._active: set[asyncio.Task[object]] = set()

    async def shutdown(self, grace_seconds: int) -> None:
        self._accepting = False
        tasks = {task for task in self._active if not task.done()}
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=grace_seconds)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def run_once(self, request_id: str) -> BatchResult:
        if not self._accepting:
            return BatchResult(
                status="cancelled",
                jobId=None,
                processedItems=0,
                errorCode="shutdown",
                requestId=request_id,
            )
        current = asyncio.current_task()
        if current is not None:
            self._active.add(current)
        try:
            return await self._run_once(request_id)
        finally:
            if current is not None:
                self._active.discard(current)

    async def _run_once(self, request_id: str) -> BatchResult:
        owner_id = f"pipeline:{uuid4()}"
        job = await self._store.claim(owner_id, self._limits.lease_seconds)
        if job is None:
            return BatchResult(status="idle", jobId=None, processedItems=0, requestId=request_id)
        job = job.model_copy(update={"owner_id": owner_id})
        self._logger.info(
            "batch_claimed",
            extra={"event": {"requestId": request_id, "jobId": str(job.id), "domain": job.domain}},
        )
        heartbeat = asyncio.create_task(self._heartbeat(job))
        log_context = sync_log_context.set({
            "requestId": request_id, "jobId": str(job.id), "domain": job.domain,
        })
        try:
            processed = await asyncio.wait_for(
                self._consume(job), timeout=self._limits.deadline_seconds
            )
            finished = await self._store.finish(job, "succeeded")
            self._logger.info(
                "batch_finished",
                extra={
                    "event": {"requestId": request_id, "jobId": str(job.id), "items": processed}
                },
            )
            return BatchResult(
                status="succeeded" if finished else "cancelled",
                jobId=job.id,
                processedItems=processed,
                requestId=request_id,
            )
        except TimeoutError:
            await self._store.finish(job, "failed", "batch_deadline_exceeded")
            return BatchResult(
                status="failed",
                jobId=job.id,
                processedItems=0,
                errorCode="batch_deadline_exceeded",
                requestId=request_id,
            )
        except MeliApiError as error:
            self._logger.warning(
                "meli_request_failed",
                extra={
                    "event": {
                        "requestId": request_id,
                        "jobId": str(job.id),
                        "errorCode": error.code,
                        "upstreamStatus": error.status_code,
                        "upstreamCode": error.upstream_code,
                    }
                },
            )
            result_status: Literal["retry_wait", "failed"] = (
                "retry_wait" if error.retryable else "failed"
            )
            if error.retryable:
                await self._store.defer(job, error.code, 60)
            else:
                await self._store.finish(
                    job, result_status, error.code, error_detail=error.upstream_code
                )
            return BatchResult(
                status=result_status,
                jobId=job.id,
                processedItems=0,
                errorCode=error.code,
                requestId=request_id,
            )
        except asyncio.CancelledError:
            try:
                await self._store.defer(job, "shutdown", 5)
            except Exception:
                self._logger.warning(
                    "shutdown_defer_failed",
                    extra={"event": {"requestId": request_id, "jobId": str(job.id)}},
                )
            raise
        except Exception:
            self._logger.exception(
                "batch_failed",
                extra={"event": {"requestId": request_id, "jobId": str(job.id)}},
            )
            await self._store.finish(job, "failed", "pipeline_unexpected_error")
            return BatchResult(
                status="failed",
                jobId=job.id,
                processedItems=0,
                errorCode="pipeline_unexpected_error",
                requestId=request_id,
            )
        finally:
            sync_log_context.reset(log_context)
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _consume(self, job: SyncJob) -> int:
        processed = 0
        checkpoint = await self._store.load_checkpoint(job)
        pages: AsyncIterator[Page] = self._provider.pages(
            job.domain,
            checkpoint,
            self._limits.max_items,
            job.organization_id,
            job.seller_account_id,
        )
        async for page in pages:
            processed += len(page.items)
            if processed > self._limits.max_items:
                raise MeliApiError("batch_item_limit_exceeded", retryable=True)
            if page.cursor is None:
                raise MeliApiError("pipeline_cursor_required", retryable=False)
            persistence_page = self._transformer.transform(
                job.domain, page, job.organization_id, job.seller_account_id
            )
            checkpointed = await self._store.persist_page(job, persistence_page)
            if not checkpointed:
                raise MeliApiError("checkpoint_rejected", retryable=True)
        return processed

    async def _heartbeat(self, job: SyncJob) -> None:
        try:
            while True:
                await asyncio.sleep(self._limits.heartbeat_seconds)
                if not await self._store.heartbeat(job, self._limits.lease_seconds):
                    return
        except asyncio.CancelledError:
            raise
