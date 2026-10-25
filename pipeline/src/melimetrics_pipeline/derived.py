import asyncio
import logging
from typing import Protocol
from uuid import uuid4

from .models import DerivedJob, DerivedResult


class DerivedStore(Protocol):
    async def claim_derived(self, owner_id: str, lease_seconds: int) -> DerivedJob | None: ...
    async def heartbeat_derived(
        self, job: DerivedJob, owner_id: str, lease_seconds: int
    ) -> bool: ...
    async def advance_derived(self, job: DerivedJob, owner_id: str, stage: str) -> bool: ...
    async def publish_derived(self, job: DerivedJob, owner_id: str) -> dict[str, object]: ...
    async def fail_derived(
        self, job: DerivedJob, owner_id: str, error_code: str, retryable: bool
    ) -> bool: ...


class DerivedRunner:
    def __init__(
        self, store: DerivedStore, *, lease_seconds: int = 120,
        heartbeat_seconds: int = 30, deadline_seconds: int = 240,
    ) -> None:
        if heartbeat_seconds >= lease_seconds:
            raise ValueError("derived_heartbeat_must_precede_lease")
        self._store = store
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._deadline_seconds = deadline_seconds
        self._logger = logging.getLogger("melimetrics.pipeline.derived")

    async def run_once(self) -> DerivedResult:
        owner = f"derived:{uuid4()}"
        job = await self._store.claim_derived(owner, self._lease_seconds)
        if job is None:
            return DerivedResult(status="idle")
        heartbeat = asyncio.create_task(self._heartbeat(job, owner))
        try:
            async with asyncio.timeout(self._deadline_seconds):
                for stage in self._stages(job):
                    if not await self._store.advance_derived(job, owner, stage):
                        return DerivedResult(
                            status="cancelled", jobId=job.id,
                            generationId=job.generation_id, errorCode="recalc_lease_lost",
                        )
                result = await self._store.publish_derived(job, owner)
            return DerivedResult(
                status="succeeded", jobId=job.id, generationId=job.generation_id,
                resultHash=str(result.get("resultHash")),
            )
        except TimeoutError:
            await self._store.fail_derived(job, owner, "recalc_deadline_exceeded", True)
            return DerivedResult(
                status="retry_wait", jobId=job.id, generationId=job.generation_id,
                errorCode="recalc_deadline_exceeded",
            )
        except asyncio.CancelledError:
            await self._store.fail_derived(job, owner, "shutdown", True)
            raise
        except Exception:
            self._logger.exception(
                "derived_recalculation_failed",
                extra={"event": {"jobId": str(job.id), "domain": job.domain}},
            )
            await self._store.fail_derived(job, owner, "derived_recalculation_failed", True)
            return DerivedResult(
                status="retry_wait", jobId=job.id, generationId=job.generation_id,
                errorCode="derived_recalculation_failed",
            )
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    @staticmethod
    def _stages(job: DerivedJob) -> tuple[str, ...]:
        if job.domain == "finance":
            return ("finance", "publish")
        if job.domain == "operations":
            return ("operations", "publish")
        return ("alerts", "publish")

    async def _heartbeat(self, job: DerivedJob, owner: str) -> None:
        while True:
            await asyncio.sleep(self._heartbeat_seconds)
            if not await self._store.heartbeat_derived(job, owner, self._lease_seconds):
                return
