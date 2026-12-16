import json
import logging
import re
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

sync_log_context: ContextVar[dict[str, str] | None] = ContextVar("sync_log_context", default=None)


def log_sync_stage(stage: str, status: int | None, **details: str | int | None) -> None:
    context = sync_log_context.get()
    if context is None or context["domain"] != "orders":
        return
    logger = logging.getLogger("melimetrics.pipeline")
    level = logging.WARNING if status is None or status >= 400 else logging.INFO
    logger.log(level, "meli_sync_stage", extra={"event": {
        **context, "stage": stage, "httpStatus": status, **details,
    }})


class JsonFormatter(logging.Formatter):
    _sensitive = re.compile(r"(?i)(authorization|token|secret|password|cookie|buyer|email)")

    @classmethod
    def _sanitize(cls, value: Any) -> Any:
        if isinstance(value, Mapping):
            return {
                str(key): "[REDACTED]" if cls._sensitive.search(str(key)) else cls._sanitize(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [cls._sanitize(item) for item in value]
        if isinstance(value, str):
            return cls._sensitive.sub("[REDACTED]", value)
        return value

    def format(self, record: logging.LogRecord) -> str:
        extra = getattr(record, "event", None)
        event = self._sanitize(extra) if isinstance(extra, Mapping) else {}
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "service": "melimetrics-pipeline",
            "environment": event.get("environment", "local"),
            "event": record.getMessage(),
            "message": self._sanitize(record.getMessage()),
            "logger": record.name,
        }
        if isinstance(event, Mapping):
            payload.update(event)
        return json.dumps(payload, default=str, separators=(",", ":"))


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
