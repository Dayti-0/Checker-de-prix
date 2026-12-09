"""Aldi: Algolia API mapping, configuration re-discovery, HTML fallback parser."""

import copy
import json
import time
from datetime import date

import httpx
import pytest

from backend.scrapers import aldi as aldi_module
from backend.scrapers.aldi import CONFIG_KEY, DEFAULT_CONFIG, AldiScraper, parse_search_html
from backend.scrapers.base import ScraperError
from tests.conftest import load_fixture

pytestmark = pytest.mark.anyio

FIXTURE_NOW = 1_796_790_000  # 2026-12-09, the reference time of the fixture


def hits(now: float = FIXTURE_NOW) -> list[dict]:
    """Fixture hits, with their timestamps moved so that ``now`` is the reference."""
    shifted = copy.deepcopy(load_fixture("aldi_algolia.json")["results"][0]["hits"])
    delta = now - FIXTURE_NOW
    for hit in shifted:
        price = hit.get("currentPrice") or {}
        for key in ("validFrom", "validUntil"):
            if key in price:
                price[key] += delta
    return shifted


def algolia_answer(now: float) -> dict:
    return {"results": [{"hits": hits(now)}]}


def by_id(products):
    return {p.id: p for p in products}


def test_hit_mapping(settings):
    scraper = AldiScraper(settings)
    products = [scraper._hit_to_product(hit, FIXTURE_NOW) for hit in hits()]
    found = by_id([p for p in products if p is not None])

    assert "aldi:9999" not in found  # expired offer
    assert "aldi:0000" not in found  # no name
    assert len(found) == 5

    espresso = found["aldi:3335"]
    assert espresso.name == "Cafe moulu espresso"
    assert espresso.brand == "Barissimo®"
    assert (espresso.price, espresso.original_price) == (2.99, 3.29)
    assert (espresso.unit_price, espresso.unit, espresso.quantity) == (11.96, "kg", "250 g")
    assert espresso.valid_until == date(2027, 1, 7)  # promo end, Paris time
    assert espresso.available_from is None
    assert espresso.category == "Épicerie sucrée"
    assert espresso.product_url == "https://www.aldi.fr/fiches-produits/cafe-moulu-espresso-3335.html"
    assert espresso.image_url.startswith("https://prd.an-pcm.com/dam/products/3335.main.png?quality=")
    assert espresso.in_stock is True

    assert found["aldi:3393"].valid_until is None  # not a promotion
    assert found["aldi:3325"].available_from == date(2026, 12, 17)  # weekly offer, not yet in store

    no_price = found["aldi:5021805"]
    assert no_price.price is None and no_price.unit is None

    grains = found["aldi:4444"]
    assert grains.promo_label == "Le 2ème à -50%"
    assert (grains.unit_price, grains.unit) == (5.49, "kg")  # derived from "1KG"
    assert grains.in_stock is False


def mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_search_through_algolia(settings):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=algolia_answer(time.time()))

    scraper = AldiScraper(settings, client=mock_client(handler))
    products = await scraper.search("café moulu")
    await scraper.aclose()

    assert len(products) == 5
    request = requests[0]
    assert request.url.host == "zyxwnao5jw-dsn.algolia.net"
    assert request.headers["x-algolia-api-key"] == DEFAULT_CONFIG.api_key
    body = json.loads(request.content)["requests"][0]
    assert body["query"] == "café moulu"
    assert body["analytics"] is False


async def test_rotated_key_is_rediscovered_and_saved(settings, db):
    new_key = "f" * 32
    fetched = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        fetched.append(url)
        if request.method == "POST":
            if request.headers["x-algolia-api-key"] == new_key and request.url.host == "newapp1234-dsn.algolia.net":
                return httpx.Response(200, json=algolia_answer(time.time()))
            return httpx.Response(403, json={"message": "Invalid Application-ID or API key"})
        if url.startswith("https://www.aldi.fr/recherche.html"):
            return httpx.Response(200, text=(
                '<script src="https://assets.adobedtm.com/launch.js"></script>'
                '<script src="/etc/clientlibs/vendor.js"></script>'
                '<script src="/etc/clientlibs/search.js"></script>'))
        if url == "https://www.aldi.fr/etc/clientlibs/vendor.js":
            return httpx.Response(200, text="var x = 1;")
        if url == "https://www.aldi.fr/etc/clientlibs/search.js":
            return httpx.Response(200, text=(
                f'algoliasearch({{appId:"NEWAPP1234",apiKey:"{new_key}"}});'
                'var idx="an_prd_fr_LANG_products3";'))
        return httpx.Response(404)

    scraper = AldiScraper(settings, db=db, client=mock_client(handler))
    products = await scraper.search("café moulu")
    await scraper.aclose()

    assert len(products) == 5
    assert not any("adobedtm" in url for url in fetched)  # third-party scripts are never fetched
    saved = json.loads(await db.get_config(CONFIG_KEY))
    assert (saved["app_id"], saved["api_key"], saved["index"]) == ("NEWAPP1234", new_key, "an_prd_fr_fr_products3")

    # The next instance starts directly with the saved configuration.
    calls = []

    def second_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=algolia_answer(time.time()))

    again = AldiScraper(settings, db=db, client=mock_client(second_handler))
    await again.search("lait")
    await again.aclose()
    assert [c.url.host for c in calls] == ["newapp1234-dsn.algolia.net"]


async def test_unexpected_answer_is_a_scraper_error(settings):
    scraper = AldiScraper(settings, client=mock_client(lambda request: httpx.Response(200, text="<html>")))
    with pytest.raises(ScraperError):
        await scraper.search("lait")
    await scraper.aclose()


async def test_falls_back_to_browser_when_api_fails(settings, monkeypatch):
    class Pool:
        async def run(self, fn, **kwargs):
            return aldi_module.PageCapture(url="https://www.aldi.fr/recherche.html", status=200,
                                           title="Recherche", html=SEARCH_PAGE)

    scraper = AldiScraper(settings, pool=Pool(),
                          client=mock_client(lambda request: httpx.Response(500)))
    products = await scraper.search("huile")
    await scraper.aclose()
    assert [p.name for p in products] == ["Huile de tournesol"]


SEARCH_PAGE = """
<div class="product-tile">
  <a href="/fiches-produits/huile-de-tournesol-5001.html">
    <div class="product-tile__image-section"><img src="https://cdn.aldi.example/huile.jpg"></div>
    <div class="product-tile__content__upper__brand-name">BELLASAN®</div>
    <div class="product-tile__content__upper__product-name">HUILE DE TOURNESOL</div>
  </a>
  <span class="tag__marker--salesunit">1L</span>
  <span class="tag__label--price">1,62 €</span>
  <span class="tag__marker--base-price">L = 1,62</span>
</div>
<div class="product-tile"><div class="product-tile__content__upper__product-name"> </div></div>
"""


def test_parse_search_html():
    products = parse_search_html(SEARCH_PAGE)
    assert len(products) == 1
    oil = products[0]
    assert (oil.name, oil.brand, oil.price) == ("Huile de tournesol", "Bellasan®", 1.62)
    assert (oil.unit_price, oil.unit, oil.quantity) == (1.62, "L", "1 L")
    assert oil.product_url == "https://www.aldi.fr/fiches-produits/huile-de-tournesol-5001.html"
