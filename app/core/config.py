from functools import lru_cache
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


# Comma-separated in the environment, e.g. GOOGLE_CLIENT_IDS=a,b
CsvList = Annotated[list[str], NoDecode, BeforeValidator(_split_csv)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["dev", "test", "staging", "production"] = "dev"
    log_level: str = "INFO"
    sentry_dsn: str | None = None

    # Async URL for the API (asyncpg); workers derive a sync (psycopg) URL from it.
    database_url: str = "postgresql+asyncpg://hoardr:hoardr@localhost:5432/hoardr"
    redis_url: str = "redis://localhost:6379/0"

    # JWT access tokens are short-lived; refresh tokens are opaque, rotated, stored hashed.
    jwt_secret: str = Field(default="dev-only-change-me-dev-only-change-me")
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 15 * 60
    refresh_token_ttl_seconds: int = 30 * 24 * 3600

    # OAuth: ID-token audiences we accept (Google web client id, Apple bundle/service ids).
    google_client_ids: CsvList = Field(default_factory=list)
    apple_audiences: CsvList = Field(default_factory=list)

    # S3-compatible object storage (SeaweedFS in dev). `s3_endpoint_url` is what the API talks to;
    # `s3_presign_endpoint_url` is the host baked into pre-signed URLs, which must be
    # reachable from the device (e.g. http://10.0.2.2:9000 on the Android emulator).
    s3_endpoint_url: str | None = None
    s3_presign_endpoint_url: str | None = None
    s3_region: str = "us-east-1"
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    s3_bucket: str = "hoardr-media"
    # Base URL photos are served from (the CDN in production).
    s3_public_base_url: str = "http://localhost:9000/hoardr-media"
    upload_url_ttl_seconds: int = 15 * 60

    # Catalog providers, tried in order on a barcode miss.
    catalog_providers: CsvList = Field(default_factory=lambda: ["upcitemdb"])
    catalog_cache_ttl_seconds: int = 7 * 24 * 3600
    upcitemdb_base_url: str = "https://api.upcitemdb.com/prod/trial"
    igdb_client_id: str | None = None
    igdb_client_secret: str | None = None

    # Moderation: "auto_approve" (dev) until a real provider is wired in.
    moderation_provider: Literal["auto_approve"] = "auto_approve"
    moderation_dev_delay_seconds: int = 3

    @property
    def sync_database_url(self) -> str:
        return self.database_url.replace("+asyncpg", "+psycopg")


@lru_cache
def get_settings() -> Settings:
    return Settings()
