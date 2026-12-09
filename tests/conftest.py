"""Shared test helpers: isolated settings, temporary database, fake scrapers.

No test touches the network, a real browser or the developer's data folder.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from backend.config import Settings
from backend.database import Database
from backend.models import ScrapedProduct
from backend.scrapers.base import BaseScraper, SearchContext
from backend.scrapers.registry import ScraperRegistry
from backend.services import search as search_module

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch):
    """No real waiting between retries in tests."""
    monkeypatch.setattr(search_module, "RETRY_BASE_DELAY", 0.0)


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "data_dir": tmp_path,
        "db_path": tmp_path / "test.db",
        "scraper_retries": 2,
        "scraper_timeout_seconds": 5,
        "http_timeout_seconds": 2,
        "rate_limit_per_minute": 0,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "test.db")
    await database.connect()
    yield database
    await database.close()


def load_fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def product(store: str = "fake", name: str = "Huile de tournesol", price: float | None = 1.99,
            **extra) -> ScrapedProduct:
    slug = re.sub(r"\W+", "-", name.lower()).strip("-")
    extra.setdefault("product_url", f"https://example.com/{store}/{slug}")
    return ScrapedProduct(store=store, store_name=store.capitalize(), name=name, price=price, **extra)


class FakeScraper(BaseScraper):
    """Scripted scraper: returns ``products`` or raises the next queued error."""

    website = "https://example.com"

    def __init__(self, key: str = "fake", *, products: list[ScrapedProduct] | None = None,
                 errors: list[Exception] | None = None, delay: float = 0.0,
                 requires_location: bool = False, location_sensitive: bool = False,
                 behaviour: Callable[[str, SearchContext | None], list[ScrapedProduct]] | None = None):
        self.key = key
        self.display_name = key.capitalize()
        self.color = "#123456"
        self.requires_location = requires_location
        self.location_sensitive = location_sensitive
        self.products = products if products is not None else []
        self.errors = list(errors or [])
        self.delay = delay
        self.behaviour = behaviour
        self.calls: list[tuple[str, str | None]] = []

    async def search(self, query: str, context: SearchContext | None = None) -> list[ScrapedProduct]:
        self.calls.append((query, context.postal_code if context else None))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.errors:
            raise self.errors.pop(0)
        if self.behaviour is not None:
            return self.behaviour(query, context)
        return [p.model_copy() for p in self.products]


def make_registry(*scrapers: BaseScraper) -> ScraperRegistry:
    return ScraperRegistry({s.key: s for s in scrapers}, pool=None)
