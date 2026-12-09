"""Application settings.

Every setting can be overridden with an environment variable prefixed with
``PRIXMALIN_`` (e.g. ``PRIXMALIN_PORT=9000``) or in a ``.env`` file at the
project root. See ``.env.example`` for the documented list.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
DEFAULT_DATA_DIR = BASE_DIR / "data"

APP_NAME = "PrixMalin"
APP_VERSION = "2.0.0"

ALL_STORES = ("aldi", "carrefour", "coursesu", "intermarche")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PRIXMALIN_",
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Server -------------------------------------------------------------
    env: Literal["development", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = Field(8000, ge=1, le=65535)
    reload: bool = False
    log_level: str = "INFO"
    # Behind a reverse proxy (nginx, Caddy, Cloud Run…), trust X-Forwarded-For
    # to identify clients for rate limiting.
    trust_proxy_headers: bool = False

    # --- Storage ------------------------------------------------------------
    data_dir: Path = DEFAULT_DATA_DIR
    db_path: Path | None = None  # defaults to <data_dir>/prixmalin.db

    # --- Cache --------------------------------------------------------------
    cache_ttl_seconds: int = Field(6 * 60 * 60, ge=0)
    # Empty result sets are cached for a shorter time: an empty answer is more
    # likely to be a transient glitch than a real "no product" answer.
    empty_cache_ttl_seconds: int = Field(30 * 60, ge=0)

    # --- Scrapers -----------------------------------------------------------
    # Comma-separated list of enabled stores (aldi,carrefour,coursesu,intermarche)
    enabled_stores: str = ",".join(ALL_STORES)
    scraper_timeout_seconds: float = Field(30.0, gt=0)
    http_timeout_seconds: float = Field(10.0, gt=0)
    scraper_retries: int = Field(2, ge=0, le=5)
    max_results_per_store: int = Field(40, ge=1, le=200)

    # --- Browser (Playwright) -------------------------------------------------
    browser_pool_size: int = Field(2, ge=1, le=8)
    browser_headless: bool = True
    # "chrome" or "msedge" to drive an installed browser instead of the
    # bundled Chromium (often less blocked by anti-bot protections).
    browser_channel: str | None = None
    browser_executable_path: str | None = None
    browser_idle_timeout_seconds: int = Field(300, ge=10)
    browser_ignore_https_errors: bool = False

    # --- Abuse protection -----------------------------------------------------
    # Max search requests per client IP per minute (0 disables the limit).
    rate_limit_per_minute: int = Field(30, ge=0)
    # Protects the endpoints that change server-wide settings
    # (Authorization: Bearer <token>). Without a token they only work in
    # development, never in production.
    admin_token: SecretStr | None = None

    # --- Defaults -------------------------------------------------------------
    default_postal_code: str | None = None

    @field_validator("default_postal_code")
    @classmethod
    def _check_postal_code(cls, value: str | None) -> str | None:
        if value in (None, ""):
            return None
        if not (len(value) == 5 and value.isdigit()):
            raise ValueError("default_postal_code doit contenir 5 chiffres")
        return value

    @field_validator("browser_channel", "browser_executable_path")
    @classmethod
    def _empty_to_none(cls, value: str | None) -> str | None:
        return value or None

    @field_validator("admin_token")
    @classmethod
    def _empty_token_to_none(cls, value: SecretStr | None) -> SecretStr | None:
        return value if value is not None and value.get_secret_value() else None

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def database_path(self) -> Path:
        return self.db_path or self.data_dir / "prixmalin.db"

    @property
    def browser_state_dir(self) -> Path:
        return self.data_dir / "browser_state"

    @property
    def enabled_store_keys(self) -> list[str]:
        keys = [k.strip().lower() for k in self.enabled_stores.split(",") if k.strip()]
        return [k for k in ALL_STORES if k in keys]


@lru_cache
def get_settings() -> Settings:
    return Settings()
