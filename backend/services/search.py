"""Multi-retailer search orchestration.

For each requested store, in parallel:

1. serve the cached answer when it is fresh (cache key = store + location +
   normalized query; empty answers expire sooner; failures are never cached);
2. otherwise scrape it, sharing a single in-flight scrape between concurrent
   identical requests ("single flight");
3. retry transient failures with exponential backoff (anti-bot blocks and
   missing postal codes are not retried);
4. record monitoring data (scraper runs) and price history.

Results are filtered by relevance per store and reported with a per-store
status so the UI can explain *why* a store has no result.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import ValidationError

from backend.config import Settings
from backend.database import Database
from backend.models import (
    BasketCompareResponse,
    BasketItemQuery,
    BasketLine,
    BasketStoreTotal,
    ScrapedProduct,
    SearchResponse,
    StoreResult,
)
from backend.scrapers.base import BaseScraper, ScraperError, SearchContext
from backend.scrapers.registry import ScraperRegistry
from backend.services.relevance import EXACT, filter_relevant, normalize_query

logger = logging.getLogger(__name__)

MAX_QUERY_LENGTH = 100

# Circuit breaker: a store that blocks us (anti-bot) is left alone for a while
# instead of making every user wait for the same failure.
BLOCKED_COOLDOWN_SECONDS = 5 * 60
ERROR_COOLDOWN_SECONDS = 2 * 60
ERRORS_BEFORE_COOLDOWN = 3
MAX_COOLDOWN_SECONDS = 60 * 60
# Exponential backoff between retries: base * 2^attempt (+ jitter).
RETRY_BASE_DELAY = 0.5

_STATUS_MESSAGES = {
    "timeout": "Le site a mis trop de temps à répondre.",
    "error": "Service momentanément indisponible, réessayez plus tard.",
}


@dataclass
class StoreOutcome:
    store: str
    store_name: str
    status: str
    products: list[ScrapedProduct] = field(default_factory=list)
    message: str | None = None
    cached: bool = False
    duration_ms: int | None = None
    fetched_at: float | None = None
    approximate: bool = False

    def to_result(self) -> StoreResult:
        return StoreResult(
            store=self.store,
            store_name=self.store_name,
            status=self.status,  # type: ignore[arg-type]
            message=self.message,
            count=len(self.products),
            cached=self.cached,
            duration_ms=self.duration_ms,
            fetched_at=(
                datetime.fromtimestamp(self.fetched_at, tz=UTC)
                if self.fetched_at else None
            ),
        )


def clean_query(query: str) -> str:
    """Trim, collapse whitespace and drop control characters."""
    # Whitespace controls (tab, newline) separate words: turn them into spaces
    # before dropping the other control characters.
    query = "".join(ch if ch.isprintable() else " " if ch.isspace() else "" for ch in query)
    return " ".join(query.split())[:MAX_QUERY_LENGTH]


def sort_products(products: list[ScrapedProduct]) -> list[ScrapedProduct]:
    """The searched item itself first, then products containing it; cheapest first."""
    return sorted(
        products,
        key=lambda p: (p.relevance < 0.999, p.relevance < EXACT, p.price is None, p.price or 0),
    )


@dataclass
class _Breaker:
    failures: int = 0
    open_until: float = 0.0
    status: str = "error"
    message: str = ""

    def record_failure(self, status: str, message: str) -> None:
        self.failures += 1
        self.status, self.message = status, message
        if status == "blocked":
            cooldown = BLOCKED_COOLDOWN_SECONDS * 2 ** (self.failures - 1)
        elif self.failures >= ERRORS_BEFORE_COOLDOWN:
            cooldown = ERROR_COOLDOWN_SECONDS * 2 ** (self.failures - ERRORS_BEFORE_COOLDOWN)
        else:
            return
        self.open_until = time.time() + min(cooldown, MAX_COOLDOWN_SECONDS)

    @property
    def is_open(self) -> bool:
        return self.open_until > time.time()


class SearchService:
    def __init__(self, registry: ScraperRegistry, db: Database, settings: Settings):
        self._registry = registry
        self._db = db
        self._settings = settings
        self._inflight: dict[str, asyncio.Task] = {}
        self._breakers: dict[str, _Breaker] = {}

    # --- public API ---------------------------------------------------------------

    def resolve_scrapers(self, stores: list[str] | None) -> list[BaseScraper]:
        available = self._registry.scrapers
        if not stores:
            return list(available.values())
        wanted = {s.strip().lower() for s in stores if s.strip()}
        return [scraper for key, scraper in available.items() if key in wanted]

    async def search(self, query: str, stores: list[str] | None = None,
                     postal_code: str | None = None, refresh: bool = False) -> SearchResponse:
        outcomes = [o async for o in self.stream(query, stores, postal_code, refresh)]
        order = {s.key: i for i, s in enumerate(self.resolve_scrapers(stores))}
        outcomes.sort(key=lambda o: order.get(o.store, 99))
        products = sort_products([p for o in outcomes for p in o.products])
        return SearchResponse(
            query=clean_query(query),
            postal_code=postal_code,
            results=products,
            stores=[o.to_result() for o in outcomes],
            approximate=bool(products) and all(
                o.approximate for o in outcomes if o.products
            ),
            errors=[
                f"{o.store_name} : {o.message}"
                for o in outcomes
                if o.status not in ("ok", "empty") and o.message
            ],
        )

    async def stream(self, query: str, stores: list[str] | None = None,
                     postal_code: str | None = None,
                     refresh: bool = False) -> AsyncIterator[StoreOutcome]:
        """Yield one outcome per store, as soon as each store answers."""
        query = clean_query(query)
        context = SearchContext(postal_code=postal_code)
        tasks = [
            asyncio.create_task(self._search_store(scraper, query, context, refresh))
            for scraper in self.resolve_scrapers(stores)
        ]
        try:
            for next_done in asyncio.as_completed(tasks):
                yield await next_done
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()

    async def compare_basket(self, items: list[BasketItemQuery], stores: list[str] | None,
                             postal_code: str | None) -> BasketCompareResponse:
        """Estimate the cost of a shopping list in each store."""
        scrapers = self.resolve_scrapers(stores)
        context = SearchContext(postal_code=postal_code)
        limiter = asyncio.Semaphore(3)

        async def search_item(item: BasketItemQuery) -> list[StoreOutcome]:
            async with limiter:
                return await asyncio.gather(*(
                    self._search_store(scraper, clean_query(item.query), context)
                    for scraper in scrapers
                ))

        per_item = await asyncio.gather(*(search_item(item) for item in items))
        totals: list[BasketStoreTotal] = []
        for index, scraper in enumerate(scrapers):
            lines: list[BasketLine] = []
            missing: list[str] = []
            statuses: list[StoreOutcome] = []
            for item, outcomes in zip(items, per_item, strict=True):
                outcome = outcomes[index]
                statuses.append(outcome)
                candidates = [
                    p for p in outcome.products
                    if p.price is not None and p.relevance >= 0.999 and not p.available_from
                    and p.in_stock is not False
                ]
                best = min(candidates, key=lambda p: p.price, default=None)
                if best is None:
                    missing.append(item.query)
                lines.append(BasketLine(
                    query=item.query,
                    quantity=item.quantity,
                    product=best,
                    line_total=round(best.price * item.quantity, 2) if best else None,
                ))
            found = sum(1 for line in lines if line.product)
            failed = [o for o in statuses if o.status not in ("ok", "empty")]
            status = "ok" if found else (failed[0].status if failed else "empty")
            totals.append(BasketStoreTotal(
                store=scraper.key,
                store_name=scraper.display_name,
                total=round(sum(line.line_total or 0 for line in lines), 2) if found else None,
                found=found,
                missing=missing,
                lines=lines,
                status=status,  # type: ignore[arg-type]
                message=failed[0].message if failed and not found else None,
            ))
        ranked = sorted(
            (t for t in totals if t.found),
            key=lambda t: (len(t.missing), t.total or 0),
        )
        return BasketCompareResponse(
            items=len(items),
            stores=totals,
            cheapest_store=ranked[0].store if ranked else None,
        )

    # --- per store ----------------------------------------------------------------

    def _cache_key(self, scraper: BaseScraper, query: str, location: str) -> str:
        return f"{scraper.key}|{location}|{normalize_query(query)}"

    def breaker_state(self, store: str) -> tuple[bool, float]:
        """(is_open, open_until) for monitoring."""
        breaker = self._breakers.get(store)
        return (breaker.is_open, breaker.open_until) if breaker else (False, 0.0)

    async def _search_store(self, scraper: BaseScraper, query: str,
                            context: SearchContext, refresh: bool = False) -> StoreOutcome:
        location = (context.postal_code or "") if scraper.location_sensitive else ""
        if scraper.requires_location and not context.postal_code:
            return StoreOutcome(
                store=scraper.key,
                store_name=scraper.display_name,
                status="location_required",
                message="Indiquez votre code postal pour voir les prix de cette enseigne.",
            )
        cache_key = self._cache_key(scraper, query, location)
        if not refresh:
            cached = await self._from_cache(scraper, query, cache_key)
            if cached is not None:
                return cached
        breaker = self._breakers.get(scraper.key)
        if breaker is not None and breaker.is_open:
            minutes = max(1, round((breaker.open_until - time.time()) / 60))
            return StoreOutcome(
                store=scraper.key,
                store_name=scraper.display_name,
                status=breaker.status,
                message=f"{breaker.message} Nouvel essai automatique dans {minutes} min.",
            )
        task = self._inflight.get(cache_key)
        if task is None:
            task = asyncio.create_task(self._fetch(scraper, query, context, cache_key, location))
            self._inflight[cache_key] = task
            task.add_done_callback(lambda _t, k=cache_key: self._inflight.pop(k, None))
        outcome = await asyncio.shield(task)
        return self._finalize(outcome, query)

    async def _from_cache(self, scraper: BaseScraper, query: str,
                          cache_key: str) -> StoreOutcome | None:
        try:
            entry = await self._db.get_cached(cache_key)
        except Exception:  # a broken cache must not break search
            logger.exception("Cache read failed")
            return None
        if entry is None:
            return None
        products: list[ScrapedProduct] = []
        for raw in entry.results:
            try:
                products.append(ScrapedProduct.model_validate(raw))
            except ValidationError:
                continue
        outcome = StoreOutcome(
            store=scraper.key,
            store_name=scraper.display_name,
            status="ok" if products else "empty",
            products=products,
            cached=True,
            duration_ms=0,
            fetched_at=entry.created_at,
        )
        return self._finalize(outcome, query)

    def _finalize(self, outcome: StoreOutcome, query: str) -> StoreOutcome:
        """Apply relevance filtering on a copy of the outcome."""
        if outcome.status not in ("ok", "empty"):
            return outcome
        products = [p.model_copy() for p in outcome.products]
        relevant, approximate = filter_relevant(products, query)
        relevant = sort_products(relevant)
        status = "ok" if relevant else "empty"
        message = None
        if status == "empty":
            message = "Aucun produit correspondant chez cette enseigne."
        elif approximate:
            message = "Pas de correspondance exacte : produits approchants."
        elif not any(p.price is not None for p in relevant):
            message = "Prix non communiqués par le site pour ces produits."
        return StoreOutcome(
            store=outcome.store,
            store_name=outcome.store_name,
            status=status,
            products=relevant,
            message=message,
            cached=outcome.cached,
            duration_ms=outcome.duration_ms,
            fetched_at=outcome.fetched_at,
            approximate=approximate,
        )

    async def _fetch(self, scraper: BaseScraper, query: str, context: SearchContext,
                     cache_key: str, location: str) -> StoreOutcome:
        settings = self._settings
        attempts = 1 + settings.scraper_retries
        hard_timeout = settings.scraper_timeout_seconds + settings.http_timeout_seconds + 5
        budget_end = time.monotonic() + hard_timeout * 1.5
        started = time.monotonic()
        last_status, last_message = "error", _STATUS_MESSAGES["error"]
        for attempt in range(attempts):
            attempt_start = time.monotonic()
            try:
                products = await asyncio.wait_for(scraper.search(query, context), hard_timeout)
            except ScraperError as exc:
                last_status, last_message = exc.status, exc.user_message
                retryable = exc.retryable
                logger.warning("%s: %s (attempt %d/%d)", scraper.key, exc, attempt + 1, attempts)
                await self._record_run(scraper, exc.status, 0, attempt_start, str(exc))
            except TimeoutError:
                last_status, last_message = "timeout", _STATUS_MESSAGES["timeout"]
                retryable = False  # the user is already waiting
                logger.warning("%s: timeout for %r", scraper.key, query)
                await self._record_run(scraper, "timeout", 0, attempt_start, "timeout")
            except Exception as exc:  # unexpected scraper bug
                last_status, last_message = "error", _STATUS_MESSAGES["error"]
                retryable = True
                logger.exception("%s: unexpected error for %r", scraper.key, query)
                await self._record_run(scraper, "error", 0, attempt_start, repr(exc))
            else:
                status = "ok" if products else "empty"
                self._breakers.pop(scraper.key, None)
                await self._record_run(scraper, status, len(products), attempt_start)
                await self._store_results(scraper, query, cache_key, location, products)
                return StoreOutcome(
                    store=scraper.key,
                    store_name=scraper.display_name,
                    status=status,
                    products=products,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    fetched_at=time.time(),
                )
            delay = RETRY_BASE_DELAY * (2 ** attempt + random.uniform(0, 0.6))
            if not retryable or attempt == attempts - 1 or time.monotonic() + delay >= budget_end:
                break
            await asyncio.sleep(delay)
        if last_status != "location_required":  # about this location, not the store
            self._breakers.setdefault(scraper.key, _Breaker()).record_failure(last_status, last_message)
        return StoreOutcome(
            store=scraper.key,
            store_name=scraper.display_name,
            status=last_status,
            message=last_message,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    async def _store_results(self, scraper: BaseScraper, query: str, cache_key: str,
                             location: str, products: list[ScrapedProduct]) -> None:
        rows = [p.model_dump(mode="json") for p in products]
        ttl = self._settings.cache_ttl_seconds if products else self._settings.empty_cache_ttl_seconds
        try:
            await self._db.set_cached(cache_key, store=scraper.key, query=normalize_query(query),
                                      location=location, results=rows, ttl_seconds=ttl)
            await self._db.record_prices(rows, location=location)
        except Exception:
            logger.exception("Failed to store results for %s", scraper.key)

    async def _record_run(self, scraper: BaseScraper, status: str, count: int,
                          started: float, error: str | None = None) -> None:
        try:
            await self._db.record_run(scraper.key, status, count,
                                      int((time.monotonic() - started) * 1000), error)
        except Exception:
            logger.exception("Failed to record scraper run")
