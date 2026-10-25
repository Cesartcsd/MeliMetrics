from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from fastapi import FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse

from . import __version__
from .config import Settings, get_settings
from .db import AsyncpgJobStore, nonce_expiry
from .logging import configure_logging
from .meli import MeliClient, build_meli_provider
from .meli_readers import build_domain_readers
from .models import BatchRequest, BatchResult
from .runner import BatchRunner, RunnerLimits
from .security import SignatureError, verify_signature


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    app.state.settings = settings
    app.state.accepting_batches = True
    app.state.store = None
    app.state.runner = None
    app.state.meli_http_client = None
    if settings.database_url and settings.internal_hmac_key:
        # O Postgres local usa o usuário administrativo apenas para permitir
        # SET ROLE; produção deve conectar diretamente com a role restrita.
        store = AsyncpgJobStore(
            settings.database_url,
            assume_pipeline_role=settings.environment in {"local", "test"},
        )
        await store.start()
        app.state.store = store
        http_client = None
        readers = None
        if settings.meli_provider == "real":
            http_client = httpx.AsyncClient()
            app.state.meli_http_client = http_client
            reader_client = MeliClient(
                http_client,
                settings.meli_base_url,
                max_attempts=settings.meli_max_attempts,
                max_backoff_seconds=settings.meli_max_backoff_seconds,
                max_response_bytes=settings.meli_max_response_bytes,
                timeout=httpx.Timeout(
                    connect=settings.meli_connect_timeout_seconds,
                    read=settings.meli_read_timeout_seconds,
                    write=settings.meli_write_timeout_seconds,
                    pool=settings.meli_pool_timeout_seconds,
                ),
            )
            readers = build_domain_readers(
                reader_client, concurrency=settings.meli_collection_concurrency
            )
        app.state.runner = BatchRunner(
            store,
            build_meli_provider(settings, http_client=http_client, readers=readers),
            RunnerLimits(
                lease_seconds=settings.lease_seconds,
                heartbeat_seconds=settings.heartbeat_seconds,
                deadline_seconds=settings.batch_deadline_seconds,
                max_items=settings.max_batch_items,
            ),
        )
    try:
        yield
    finally:
        app.state.accepting_batches = False
        shutdown = getattr(app.state.runner, "shutdown", None)
        if shutdown is not None:
            await shutdown(settings.shutdown_grace_seconds)
        if app.state.store is not None:
            await app.state.store.close()
        if app.state.meli_http_client is not None:
            await app.state.meli_http_client.aclose()


def create_app() -> FastAPI:
    app = FastAPI(title="MeliMetrics Pipeline", version=__version__, lifespan=lifespan)

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        settings: Settings = (
            app.state.settings if hasattr(app.state, "settings") else get_settings()
        )
        return {"status": "ok", "environment": settings.environment}

    @app.get("/ready", tags=["system"])
    async def ready() -> dict[str, str]:
        configured = bool(
            getattr(app.state, "accepting_batches", False)
            and getattr(app.state, "store", None) is not None
            and getattr(app.state, "runner", None) is not None
        )
        return {"status": "ready" if configured else "not_ready"}

    @app.post("/internal/run-batch", tags=["internal"])
    async def run_batch(
        request: Request,
        x_meli_signature: str | None = Header(default=None),
        x_meli_timestamp: str | None = Header(default=None),
        x_meli_nonce: str | None = Header(default=None),
        x_meli_audience: str | None = Header(default=None),
        x_meli_kid: str | None = Header(default=None),
    ) -> JSONResponse:
        settings: Settings = app.state.settings
        runner: BatchRunner | None = app.state.runner
        store: AsyncpgJobStore | None = app.state.store
        request_id = request.headers.get("x-request-id") or str(uuid4())
        if (
            not app.state.accepting_batches
            or runner is None
            or store is None
            or settings.internal_hmac_key is None
        ):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="pipeline_not_configured"
            )
        body = await request.body()
        try:
            verified = verify_signature(
                method=request.method,
                path=request.url.path,
                body=body,
                signature=x_meli_signature,
                timestamp=x_meli_timestamp,
                nonce=x_meli_nonce,
                audience=x_meli_audience,
                key_id=x_meli_kid,
                current_secret=settings.internal_hmac_key.get_secret_value(),
                previous_secret=(
                    settings.previous_internal_hmac_key.get_secret_value()
                    if settings.previous_internal_hmac_key
                    else None
                ),
            )
        except SignatureError as error:
            return JSONResponse({"code": str(error), "requestId": request_id}, status_code=401)
        if not await store.register_nonce(
            verified.nonce_hash, "edge-to-pipeline", nonce_expiry(datetime.now(UTC))
        ):
            return JSONResponse(
                {"code": "nonce_replayed", "requestId": request_id}, status_code=409
            )
        try:
            BatchRequest.model_validate_json(body or b"{}")
        except ValueError:
            return JSONResponse(
                {"code": "invalid_batch_request", "requestId": request_id}, status_code=400
            )
        result: BatchResult = await runner.run_once(request_id)
        return JSONResponse(
            result.model_dump(by_alias=True, mode="json"),
            status_code=202 if result.status != "failed" else 503,
        )

    return app


app = create_app()
