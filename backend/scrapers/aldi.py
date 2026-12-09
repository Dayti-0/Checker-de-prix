"""Aldi France.

aldi.fr searches its catalogue from the browser through Algolia, with a public
*search-only* key embedded in the site's JavaScript. Calling that JSON API
directly is ~15x faster than rendering the page in a browser (≈0.5 s instead
of ≈9 s) and returns structured data: unit prices, promotions, validity dates.

Resilience:
1. the configuration (app id, key, index) is cached in the database;
2. if Algolia rejects it, it is re-discovered from the site's JS bundles;
3. as a last resort the search page is rendered in a browser and parsed.
Prices are national: no store selection is needed.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from functools import partial
from typing import Any
from urllib.parse import quote, urljoin

import httpx
from bs4 import BeautifulSoup

from backend.config import Settings
from backend.database import Database
from backend.models import ScrapedProduct
from backend.scrapers.base import (
    BaseScraper,
    ScraperBlockedError,
    ScraperError,
    SearchContext,
)
from backend.scrapers.browser import (
    BrowserPool,
    PageCapture,
    accept_cookies,
    is_challenge_page,
)
from backend.scrapers.parsing import (
    absolute_url,
    compute_unit_price,
    dedupe_products,
    format_quantity,
    normalize_unit,
    parse_price,
    parse_quantity,
    parse_unit_price,
)

try:  # Windows has no IANA database unless the "tzdata" package is installed
    from zoneinfo import ZoneInfo

    PARIS = ZoneInfo("Europe/Paris")
except Exception:  # noqa: BLE001
    PARIS = timezone.utc

logger = logging.getLogger(__name__)

BASE_URL = "https://www.aldi.fr"
SEARCH_PAGE_URL = BASE_URL + "/recherche.html?query={query}"
PRODUCT_URL = BASE_URL + "/fiches-produits/{slug}.html"
CONFIG_KEY = "aldi_algolia_config"
CONFIG_MAX_AGE = 7 * 24 * 3600
IMAGE_PARAMS = "?quality=80&format=webply&width=400&height=400&fit=bounds&canvas=400%2C400"

_ATTRIBUTES = [
    "objectID", "name", "brandName", "currentPrice", "promotionPrices", "salesUnit", "assets",
    "productSlug", "hierarchicalCategories", "isAvailable",
]


@dataclass
class AlgoliaConfig:
    app_id: str
    api_key: str
    index: str
    discovered_at: float = 0.0

    @property
    def endpoint(self) -> str:
        return f"https://{self.app_id.lower()}-dsn.algolia.net/1/indexes/*/queries"


# Public search-only configuration used by www.aldi.fr (visible to every
# visitor in the site's JavaScript). Re-discovered automatically if it changes.
DEFAULT_CONFIG = AlgoliaConfig(
    app_id="ZYXWNAO5JW",
    api_key="0be18c82cc8e81a4701d80b60c41ad2e",
    index="an_prd_fr_fr_products2",
)

_APP_KEY_PATTERNS = (
    re.compile(r'appId\s*:\s*"([A-Z0-9]{10})"\s*,\s*apiKey\s*:\s*"([a-f0-9]{32})"'),
    re.compile(r'\(\s*"([A-Z0-9]{10})"\s*,\s*"([a-f0-9]{32})"\s*\)'),
)
_INDEX_PATTERN = re.compile(r"an_prd_fr_(?:LANG|fr)_products\d*")


class AldiScraper(BaseScraper):
    key = "aldi"
    display_name = "Aldi"
    website = BASE_URL
    color = "#0a66c2"

    def __init__(self, settings: Settings, db: Database | None = None,
                 pool: BrowserPool | None = None,
                 client: httpx.AsyncClient | None = None):
        self._settings = settings
        self._db = db
        self._pool = pool
        self._client = client
        self._config: AlgoliaConfig | None = None

    # --- public API -----------------------------------------------------------

    async def search(self, query: str, context: SearchContext | None = None) -> list[ScrapedProduct]:
        try:
            return await self._search_api(query)
        except ScraperError as exc:
            if self._pool is None:
                raise
            logger.warning("Aldi API unavailable (%s), falling back to the browser", exc)
            return await self._search_browser(query)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # --- Algolia API ------------------------------------------------------------

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._settings.http_timeout_seconds,
                follow_redirects=True,
                headers={
                    "Origin": BASE_URL,
                    "Referer": BASE_URL + "/",
                    "Accept": "application/json",
                    "User-Agent": "Mozilla/5.0 (compatible; PrixMalin/2.0)",
                },
            )
        return self._client

    async def _search_api(self, query: str) -> list[ScrapedProduct]:
        config = await self._load_config()
        try:
            hits = await self._query_algolia(config, query)
        except _AlgoliaAuthError:
            logger.info("Aldi: Algolia configuration rejected, re-discovering it")
            config = await self._discover_config()
            hits = await self._query_algolia(config, query)
        now = time.time()
        products = [p for p in (self._hit_to_product(h, now) for h in hits) if p is not None]
        return products[: self._settings.max_results_per_store]

    async def _query_algolia(self, config: AlgoliaConfig, query: str,
                             hits_per_page: int = 60) -> list[dict]:
        payload = {
            "requests": [
                {
                    "indexName": config.index,
                    "query": query,
                    "hitsPerPage": hits_per_page,
                    "attributesToRetrieve": _ATTRIBUTES,
                    "attributesToHighlight": [],
                    "analytics": False,
                    "clickAnalytics": False,
                }
            ]
        }
        headers = {
            "x-algolia-application-id": config.app_id,
            "x-algolia-api-key": config.api_key,
        }
        try:
            resp = await self._http().post(config.endpoint, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise ScraperError(f"Algolia request failed: {exc!r}") from exc
        if resp.status_code in (401, 403, 404):
            raise _AlgoliaAuthError(f"Algolia HTTP {resp.status_code}")
        if resp.status_code >= 400:
            raise ScraperError(f"Algolia HTTP {resp.status_code}")
        try:
            results = resp.json()["results"]
            return list(results[0].get("hits") or [])
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ScraperError(f"unexpected Algolia response: {exc!r}") from exc

    async def _load_config(self) -> AlgoliaConfig:
        if self._config is not None:
            return self._config
        config = DEFAULT_CONFIG
        if self._db is not None:
            raw = await self._db.get_config(CONFIG_KEY)
            if raw:
                try:
                    config = AlgoliaConfig(**json.loads(raw))
                except (TypeError, ValueError):
                    logger.warning("Aldi: ignoring invalid cached Algolia configuration")
        self._config = config
        return config

    async def _discover_config(self) -> AlgoliaConfig:
        """Find the Algolia app id, search key and index in aldi.fr's JS bundles."""
        client = self._http()
        try:
            page = await client.get(SEARCH_PAGE_URL.format(query="lait"))
            page.raise_for_status()
        except httpx.HTTPError as exc:
            raise ScraperError(f"cannot load aldi.fr to discover Algolia config: {exc!r}") from exc
        # Only the site's own bundles (skip third-party tags such as analytics).
        scripts = [
            src for src in re.findall(r'<script[^>]+src="([^"]+\.js)"', page.text)
            if src.startswith("/") and not src.startswith("//")
        ]
        candidates: list[tuple[str, str]] = []
        index: str | None = None
        downloaded = 0
        for src in scripts[:60]:
            if candidates and index:
                break
            try:
                resp = await client.get(urljoin(BASE_URL, src))
            except httpx.HTTPError:
                continue
            if resp.status_code != 200:
                continue
            downloaded += len(resp.content)
            text = resp.text
            for pattern in _APP_KEY_PATTERNS:
                for app_id, api_key in pattern.findall(text):
                    if (app_id, api_key) not in candidates:
                        candidates.append((app_id, api_key))
            if index is None:
                match = _INDEX_PATTERN.search(text)
                if match:
                    index = match.group(0).replace("LANG", "fr")
            if downloaded > 15_000_000:
                break
        index = index or DEFAULT_CONFIG.index
        for app_id, api_key in candidates:
            config = AlgoliaConfig(app_id=app_id, api_key=api_key, index=index,
                                   discovered_at=time.time())
            try:
                await self._query_algolia(config, "lait", hits_per_page=1)
            except ScraperError:
                continue
            self._config = config
            if self._db is not None:
                await self._db.set_config(CONFIG_KEY, json.dumps(asdict(config)))
            logger.info("Aldi: discovered Algolia configuration (index %s)", index)
            return config
        raise ScraperError("no working Algolia configuration found on aldi.fr")

    def _hit_to_product(self, hit: dict, now: float) -> ScrapedProduct | None:
        name = hit.get("name")
        if not isinstance(name, str) or not name.strip():
            return None
        current = hit.get("currentPrice") if isinstance(hit.get("currentPrice"), dict) else {}
        valid_from = current.get("validFrom")
        valid_until = current.get("validUntil")
        if isinstance(valid_until, (int, float)) and valid_until < now:
            return None  # expired offer still in the index

        price = parse_price(current.get("priceValue"))
        strike = current.get("strikePrice") if isinstance(current.get("strikePrice"), dict) else {}
        original_price = parse_price(strike.get("strikePriceValue"))
        labels = current.get("priceTagLabels") if isinstance(current.get("priceTagLabels"), dict) else {}
        promo_label = _sentence_case(labels.get("promoText1") or "") or None

        unit_price = unit = note = None
        base_prices = current.get("basePrice")
        if isinstance(base_prices, list) and base_prices and isinstance(base_prices[0], dict):
            base = base_prices[0]
            unit_price = parse_price(base.get("basePriceValue"))
            unit = normalize_unit(base.get("basePriceScale"))
            note = base.get("basePriceAdditionalInformation")
        quantity_raw = hit.get("salesUnit") if isinstance(hit.get("salesUnit"), str) else None
        parsed_qty = parse_quantity(quantity_raw)
        quantity = format_quantity(*parsed_qty) if parsed_qty else quantity_raw
        if (unit_price is None or unit is None) and price is not None:
            derived = compute_unit_price(price, quantity_raw)
            if derived:
                unit_price, unit = derived

        is_promo = bool(original_price or promo_label or hit.get("promotionPrices"))
        available_from = _to_date(valid_from) if isinstance(valid_from, (int, float)) and valid_from > now else None
        promo_until = None
        if is_promo and isinstance(valid_until, (int, float)) and valid_until - now < 60 * 86400:
            promo_until = _to_date(valid_until)

        categories = hit.get("hierarchicalCategories") or {}
        lvl0 = categories.get("lvl0") if isinstance(categories, dict) else None
        category = lvl0[0] if isinstance(lvl0, list) and lvl0 else None

        image = None
        for asset in hit.get("assets") or []:
            if isinstance(asset, dict) and asset.get("type") == "primary" and asset.get("url"):
                image = str(asset["url"]).split("?")[0] + IMAGE_PARAMS
                break

        slug = hit.get("productSlug")
        brand = hit.get("brandName")
        try:
            return ScrapedProduct(
                id=f"aldi:{hit.get('objectID') or slug or name}",
                store=self.key,
                store_name=self.display_name,
                name=_sentence_case(name),
                brand=_title_case(brand) if isinstance(brand, str) else None,
                price=price,
                unit_price=unit_price,
                unit=unit,
                quantity=quantity,
                original_price=original_price,
                promo_label=promo_label,
                price_note=note if isinstance(note, str) else None,
                available_from=available_from,
                valid_until=promo_until,
                category=category,
                image_url=image,
                product_url=PRODUCT_URL.format(slug=quote(slug)) if isinstance(slug, str) and slug else "",
                in_stock=hit.get("isAvailable") if isinstance(hit.get("isAvailable"), bool) else None,
            )
        except ValueError:
            return None

    # --- browser fallback -------------------------------------------------------

    async def _search_browser(self, query: str) -> list[ScrapedProduct]:
        assert self._pool is not None
        capture: PageCapture = await self._pool.run(
            partial(_capture_search_page, SEARCH_PAGE_URL.format(query=quote(query))),
            timeout=self._settings.scraper_timeout_seconds,
        )
        if is_challenge_page(capture.title, capture.html):
            raise ScraperBlockedError("aldi.fr served an anti-bot challenge")
        products = parse_search_html(capture.html)
        return products[: self._settings.max_results_per_store]


class _AlgoliaAuthError(ScraperError):
    pass


def _capture_search_page(url: str, page: Any) -> PageCapture:
    response = page.goto(url, wait_until="domcontentloaded")
    accept_cookies(page)
    try:
        page.wait_for_selector(".product-tile", timeout=12_000)
        page.wait_for_timeout(800)
    except Exception:  # noqa: BLE001 - no results or slow page: parse what we have
        pass
    return PageCapture(url=page.url, status=response.status if response else None,
                       title=page.title(), html=page.content())


def parse_search_html(html: str) -> list[ScrapedProduct]:
    """Parse product tiles from a rendered aldi.fr search page."""
    soup = BeautifulSoup(html, "html.parser")
    products: list[ScrapedProduct] = []
    for tile in soup.select(".product-tile"):
        name_el = tile.select_one(".product-tile__content__upper__product-name")
        if not name_el or not name_el.get_text(strip=True):
            continue
        name = name_el.get_text(" ", strip=True)
        brand_el = tile.select_one(".product-tile__content__upper__brand-name")
        brand = brand_el.get_text(" ", strip=True) if brand_el else None
        price_el = tile.select_one("[data-testid$='tag-current-price-amount']") or tile.select_one(
            ".tag__label--price"
        )
        price = parse_price(price_el.get_text(" ", strip=True)) if price_el else None
        unit_el = tile.select_one(".tag__marker--base-price")
        unit_label = unit_el.get_text(" ", strip=True) if unit_el else None
        parsed_unit = parse_unit_price(unit_label)
        qty_el = tile.select_one(".tag__marker--salesunit")
        quantity_raw = qty_el.get_text(" ", strip=True) if qty_el else None
        parsed_qty = parse_quantity(quantity_raw)
        if parsed_unit is None:
            parsed_unit = compute_unit_price(price, quantity_raw)
        img = tile.select_one(".product-tile__image-section img")
        link = tile.select_one("a[href]")
        try:
            products.append(
                ScrapedProduct(
                    store="aldi",
                    store_name="Aldi",
                    name=_sentence_case(name),
                    brand=_title_case(brand) if brand else None,
                    price=price,
                    unit_price=parsed_unit[0] if parsed_unit else None,
                    unit=parsed_unit[1] if parsed_unit else None,
                    price_per_unit=unit_label,
                    quantity=format_quantity(*parsed_qty) if parsed_qty else quantity_raw,
                    image_url=absolute_url(img.get("src"), BASE_URL) if img else None,
                    product_url=absolute_url(link.get("href"), BASE_URL) if link else "",
                )
            )
        except ValueError:
            continue
    return dedupe_products(products)


def _to_date(timestamp: float) -> date:
    return datetime.fromtimestamp(timestamp, tz=PARIS).date()


def _sentence_case(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    letters = [c for c in text if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.7:
        text = text[:1].upper() + text[1:].lower()
    return text


def _title_case(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    letters = [c for c in text if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.7:
        return " ".join(w[:1].upper() + w[1:].lower() for w in text.split(" "))
    return text
