from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    environment: Literal["local", "test", "production"] = Field(
        default="local", validation_alias="MELIMETRICS_ENV"
    )
    log_level: str = "INFO"
    database_url: str | None = None
    internal_hmac_key: SecretStr | None = None
    previous_internal_hmac_key: SecretStr | None = None
    batch_deadline_seconds: int = Field(default=40, ge=1, le=300)
    lease_seconds: int = Field(default=90, ge=30, le=900)
    heartbeat_seconds: int = Field(default=30, ge=5, le=300)
    max_batch_items: int = Field(default=100, ge=1, le=1000)
    shutdown_grace_seconds: int = Field(default=15, ge=1, le=120)
    write_operations_enabled: Literal[False] = False
    meli_provider: Literal["synthetic", "real"] = "synthetic"
    meli_base_url: str = "https://api.mercadolibre.com"
    token_broker_url: str | None = None
    meli_max_attempts: int = Field(default=3, ge=1, le=8)
    meli_max_backoff_seconds: float = Field(default=15, ge=0, le=300)
    meli_max_response_bytes: int = Field(default=5_000_000, ge=1_024, le=50_000_000)
    meli_connect_timeout_seconds: float = Field(default=5, gt=0, le=60)
    meli_read_timeout_seconds: float = Field(default=20, gt=0, le=120)
    meli_write_timeout_seconds: float = Field(default=5, gt=0, le=60)
    meli_pool_timeout_seconds: float = Field(default=5, gt=0, le=60)
    meli_collection_concurrency: int = Field(default=4, ge=1, le=8)
    meli_backfill_days: int = Field(default=7, ge=1, le=30)
    meli_overlap_minutes: int = Field(default=10, ge=1, le=60)
    synthetic_delay_seconds: float = Field(default=0, ge=0, le=60)

    model_config = SettingsConfigDict(
        env_prefix="MELIMETRICS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    @model_validator(mode="after")
    def validate_meli_transport(self) -> "Settings":
        if self.environment == "production" and not self.meli_base_url.startswith("https://"):
            raise ValueError("MELIMETRICS_MELI_BASE_URL deve usar HTTPS em produção.")
        return self

    def require_internal_database(self) -> tuple[str, SecretStr]:
        if not self.database_url or not self.internal_hmac_key:
            raise ValueError(
                "MELIMETRICS_DATABASE_URL e MELIMETRICS_INTERNAL_HMAC_KEY são obrigatórias."
            )
        return self.database_url, self.internal_hmac_key


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
