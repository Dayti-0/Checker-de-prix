"""Builds the enabled scrapers and owns their shared resources."""

from __future__ import annotations

import asyncio
import logging

from backend.config import Settings
from backend.database import Database
from backend.scrapers.aldi import AldiScraper
from backend.scrapers.base import BaseScraper
from backend.scrapers.browser import BrowserPool
from backend.scrapers.carrefour import CarrefourScraper
from backend.scrapers.coursesu import CoursesUScraper
from backend.scrapers.intermarche import IntermarcheScraper

logger = logging.getLogger(__name__)


class ScraperRegistry:
    def __init__(self, scrapers: dict[str, BaseScraper], pool: BrowserPool | None = None):
        self.scrapers = scrapers
        self.pool = pool

    @classmethod
    def build(cls, settings: Settings, db: Database) -> ScraperRegistry:
        pool = BrowserPool(settings)
        available: dict[str, BaseScraper] = {
            "aldi": AldiScraper(settings, db=db, pool=pool),
            "carrefour": CarrefourScraper(settings, pool),
            "coursesu": CoursesUScraper(settings, pool),
            "intermarche": IntermarcheScraper(settings, pool),
        }
        scrapers = {key: available[key] for key in settings.enabled_store_keys}
        logger.info("Enabled stores: %s", ", ".join(scrapers) or "none")
        return cls(scrapers, pool)

    def get(self, key: str) -> BaseScraper | None:
        return self.scrapers.get(key)

    async def aclose(self) -> None:
        for scraper in self.scrapers.values():
            try:
                await scraper.aclose()
            except Exception:  # noqa: BLE001
                logger.exception("Error while closing %s", scraper.key)
        if self.pool is not None:
            await asyncio.to_thread(self.pool.close)
