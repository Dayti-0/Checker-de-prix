"""Shared implementation for retailers that must be rendered in a browser.

Carrefour, Courses U and Intermarché render their search results with
JavaScript and protect their sites with anti-bot services. Each of them only
declares its URLs and CSS selectors; the browser job (navigation, consent
banner, challenge detection, API interception) and the extraction pipeline
are shared:

1. schema.org JSON-LD embedded in the page,
2. application state embedded in the page (__NEXT_DATA__, __NUXT__…),
3. JSON responses of the site's own API calls (intercepted),
4. HTML product cards (CSS selectors), as a last resort.

The extraction works on a ``PageCapture`` (HTML + JSON payloads) so it is
unit-tested offline with fixtures.
"""

from __future__ import annotations

import logging
import re
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote, quote_plus

from bs4 import BeautifulSoup, Tag

from backend.config import Settings
from backend.models import ScrapedProduct
from backend.scrapers.base import (
    BaseScraper,
    LocationRequiredError,
    ScraperBlockedError,
    SearchContext,
)
from backend.scrapers.browser import (
    BrowserPool,
    PageCapture,
    accept_cookies,
    collect_json_responses,
    is_challenge_page,
    wait_for_challenge,
)
from backend.scrapers.parsing import (
    absolute_url,
    compute_unit_price,
    dedupe_products,
    extract_embedded_json,
    iter_product_dicts,
    parse_price,
    parse_quantity,
    parse_unit_price,
    product_from_dict,
    products_from_jsonld,
)

logger = logging.getLogger(__name__)


class BrowserRetailerScraper(BaseScraper):
    base_url: ClassVar[str]
    # "{query}" is replaced by the URL-encoded query.
    search_url: ClassVar[str]
    # True when the query is a path segment (quote) rather than a parameter.
    query_in_path: ClassVar[bool] = False
    # Selector that signals that results are displayed.
    results_selector: ClassVar[str] = "article, [class*='product']"
    # Fragments of the site's own API URLs worth intercepting.
    api_url_keywords: ClassVar[tuple[str, ...]] = ("search", "product", "recherche")

    card_selectors: ClassVar[tuple[str, ...]] = ()
    name_selectors: ClassVar[tuple[str, ...]] = ()
    brand_selectors: ClassVar[tuple[str, ...]] = ()
    price_selectors: ClassVar[tuple[str, ...]] = ()
    unit_price_selectors: ClassVar[tuple[str, ...]] = ()
    quantity_selectors: ClassVar[tuple[str, ...]] = ()

    # Store selection (best effort, selectors are site specific).
    store_button_selectors: ClassVar[tuple[str, ...]] = ()
    store_input_selectors: ClassVar[tuple[str, ...]] = ()
    store_result_selectors: ClassVar[tuple[str, ...]] = ()

    def __init__(self, settings: Settings, pool: BrowserPool):
        self._settings = settings
        self._pool = pool

    # --- public API -----------------------------------------------------------

    def build_search_url(self, query: str) -> str:
        encoded = quote(query, safe="") if self.query_in_path else quote_plus(query)
        return self.search_url.format(query=encoded)

    async def search(self, query: str, context: SearchContext | None = None) -> list[ScrapedProduct]:
        context = context or SearchContext()
        if self.requires_location and not context.postal_code:
            raise LocationRequiredError(f"{self.key}: postal code required")
        postal_code = context.postal_code if self.location_sensitive else None
        state_path = self._state_path(postal_code)
        capture: PageCapture = await self._pool.run(
            partial(self._capture, query, postal_code, state_path.is_file()),
            timeout=self._settings.scraper_timeout_seconds,
            storage_state=state_path,
            save_storage_state=True,
        )
        products = self.parse_capture(capture)
        if not products and is_challenge_page(capture.title, capture.html):
            raise ScraperBlockedError("anti-bot challenge on search page")
        return products[: self._settings.max_results_per_store]

    async def setup_location(self, postal_code: str) -> bool:
        state_path = self._state_path(postal_code)
        return await self._pool.run(
            partial(self._select_store, postal_code),
            timeout=self._settings.scraper_timeout_seconds,
            storage_state=state_path,
            save_storage_state=True,
        )

    # --- browser jobs (run in a pool worker thread) ------------------------------

    def _state_path(self, postal_code: str | None) -> Path:
        suffix = postal_code or "default"
        return self._settings.browser_state_dir / f"{self.key}-{suffix}.json"

    def _capture(self, query: str, postal_code: str | None, has_state: bool, page: Any) -> PageCapture:
        payloads: list = []
        collect_json_responses(page, self.api_url_keywords, payloads)
        if postal_code and not has_state and self.store_input_selectors:
            try:
                self._select_store(postal_code, page)
            except ScraperBlockedError:
                raise
            except Exception as exc:  # noqa: BLE001 - best effort
                logger.info("%s: automatic store selection failed: %s", self.key, exc)
        response = page.goto(self.build_search_url(query), wait_until="domcontentloaded")
        wait_for_challenge(page)
        accept_cookies(page)
        # Timeouts are expected (no result, endless background requests):
        # parse whatever has been rendered.
        with suppress(Exception):
            page.wait_for_selector(self.results_selector, timeout=10_000)
        with suppress(Exception):
            page.wait_for_load_state("networkidle", timeout=5_000)
        return PageCapture(
            url=page.url,
            status=response.status if response else None,
            title=page.title(),
            html=page.content(),
            json_payloads=payloads,
        )

    def _select_store(self, postal_code: str, page: Any) -> bool:
        """Pick the first store suggested for ``postal_code`` (best effort)."""
        page.goto(self.base_url, wait_until="domcontentloaded")
        wait_for_challenge(page)
        accept_cookies(page)
        for selector in self.store_button_selectors:
            button = page.locator(selector).first
            if button.count() and button.is_visible():
                button.click()
                page.wait_for_timeout(1_000)
                break
        for selector in self.store_input_selectors:
            field = page.locator(selector).first
            if not (field.count() and field.is_visible()):
                continue
            field.fill(postal_code)
            page.wait_for_timeout(1_200)
            field.press("Enter")
            page.wait_for_timeout(2_000)
            for result_selector in self.store_result_selectors:
                result = page.locator(result_selector).first
                if result.count() and result.is_visible():
                    result.click()
                    page.wait_for_timeout(2_000)
                    logger.info("%s: store selected for %s", self.key, postal_code)
                    return True
            break
        logger.info("%s: could not select a store for %s", self.key, postal_code)
        return False

    # --- extraction (pure, unit-tested) -------------------------------------------

    def parse_capture(self, capture: PageCapture) -> list[ScrapedProduct]:
        common = {"store": self.key, "store_name": self.display_name, "base_url": self.base_url}
        jsonld, states = extract_embedded_json(capture.html)
        products = products_from_jsonld(jsonld, **common)
        for document in states + [payload for _url, payload in capture.json_payloads]:
            for item in iter_product_dicts(document):
                product = product_from_dict(item, **common)
                if product:
                    products.append(product)
        if not any(p.price is not None for p in products):
            html_products = self.parse_html(capture.html)
            if html_products:
                products = html_products
        return dedupe_products(products)

    def parse_html(self, html: str) -> list[ScrapedProduct]:
        soup = BeautifulSoup(html, "html.parser")
        cards: list[Tag] = []
        for selector in self.card_selectors:
            cards = soup.select(selector)
            if cards:
                break
        products: list[ScrapedProduct] = []
        for card in cards:
            product = self._parse_card(card)
            if product:
                products.append(product)
        return products

    def _parse_card(self, card: Tag) -> ScrapedProduct | None:
        name = _first_text(card, self.name_selectors, prefer_title=True)
        if not name or len(name) < 3:
            return None
        price_text = _first_text(card, self.price_selectors)
        price = parse_price(price_text) if price_text else None
        unit_label = _first_text(card, self.unit_price_selectors)
        parsed_unit = parse_unit_price(unit_label)
        quantity = _first_text(card, self.quantity_selectors)
        if quantity and not parse_quantity(quantity):
            quantity = None
        if parsed_unit is None:
            parsed_unit = compute_unit_price(price, quantity) or compute_unit_price(price, name)
        image = None
        img = card.select_one("img")
        if img is not None:
            image = img.get("src") or img.get("data-src")
            if (not image or image.startswith("data:")) and img.get("srcset"):
                image = img["srcset"].split(",")[0].strip().split(" ")[0]
        link = card.select_one("a[href]")
        try:
            return ScrapedProduct(
                store=self.key,
                store_name=self.display_name,
                name=name,
                brand=_first_text(card, self.brand_selectors),
                price=price,
                unit_price=parsed_unit[0] if parsed_unit else None,
                unit=parsed_unit[1] if parsed_unit else None,
                price_per_unit=unit_label,
                quantity=quantity,
                image_url=absolute_url(image, self.base_url),
                product_url=absolute_url(link.get("href"), self.base_url) if link else "",
            )
        except ValueError:
            return None


def _first_text(card: Tag, selectors: tuple[str, ...], prefer_title: bool = False) -> str | None:
    for selector in selectors:
        element = card.select_one(selector)
        if element is None:
            continue
        text = element.get("title") if prefer_title else None
        text = text or element.get_text(" ", strip=True)
        text = re.sub(r"\s+", " ", text or "").strip()
        if text:
            return text
    return None
