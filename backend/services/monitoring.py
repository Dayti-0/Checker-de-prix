"""Scraper health, computed from the recorded scraper runs."""

from __future__ import annotations

from datetime import datetime, timezone

from backend.database import Database
from backend.models import StoreHealth
from backend.scrapers.base import BaseScraper


async def store_health(db: Database, scraper: BaseScraper) -> StoreHealth:
    stats = await db.run_stats(scraper.key)
    rate = stats.successes / stats.runs if stats.runs else None
    if rate is None:
        status = "unknown"
    elif rate >= 0.8:
        status = "ok"
    elif rate >= 0.3:
        status = "degraded"
    else:
        status = "down"
    return StoreHealth(
        store=scraper.key,
        store_name=scraper.display_name,
        status=status,
        runs_24h=stats.runs,
        success_rate_24h=round(rate, 3) if rate is not None else None,
        last_success_at=(
            datetime.fromtimestamp(stats.last_success_at, tz=timezone.utc)
            if stats.last_success_at else None
        ),
        last_status=stats.last_status,
        last_error=stats.last_error,
    )
