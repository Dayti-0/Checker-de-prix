"""Browser-rendered retailers: offline extraction from captured pages."""

import pytest

from backend.scrapers.base import LocationRequiredError, ScraperBlockedError, SearchContext
from backend.scrapers.browser import PageCapture, is_challenge_page
from backend.scrapers.carrefour import CarrefourScraper
from backend.scrapers.coursesu import CoursesUScraper
from backend.scrapers.intermarche import IntermarcheScraper

pytestmark = pytest.mark.anyio


def capture(html: str = "<html></html>", title: str = "Résultats", payloads=None) -> PageCapture:
    return PageCapture(url="https://shop.example/s?q=x", status=200, title=title, html=html,
                       json_payloads=payloads or [])


class FakePool:
    def __init__(self, result: PageCapture):
        self.result = result
        self.calls = []

    async def run(self, fn, **kwargs):
        self.calls.append(kwargs)
        return self.result


def test_build_search_url(settings):
    assert CarrefourScraper(settings, FakePool(capture())).build_search_url("huile & co") == \
        "https://www.carrefour.fr/s?q=huile+%26+co"
    assert IntermarcheScraper(settings, FakePool(capture())).build_search_url("huile/olive") == \
        "https://www.intermarche.com/recherche/huile%2Folive"


def test_parse_capture_from_jsonld(settings):
    html = """<script type="application/ld+json">{"@type": "ItemList", "itemListElement": [
        {"item": {"@type": "Product", "name": "Huile de tournesol 1L", "sku": "111",
                  "brand": {"name": "Lesieur"}, "url": "/p/huile-111",
                  "offers": {"price": 2.95}}}]}</script>"""
    products = CarrefourScraper(settings, FakePool(capture())).parse_capture(capture(html))
    assert len(products) == 1
    oil = products[0]
    assert (oil.id, oil.store, oil.store_name) == ("carrefour:111", "carrefour", "Carrefour")
    assert (oil.price, oil.unit_price, oil.unit) == (2.95, 2.95, "L")
    assert oil.product_url == "https://www.carrefour.fr/p/huile-111"


def test_parse_capture_from_intercepted_api(settings):
    payload = {"data": {"products": [
        {"id": "a1", "title": "Farine de blé T45", "price": {"amount": "0,79 €"}, "packaging": "1 kg",
         "image": {"url": "https://cdn.example/farine.jpg"}, "url": "/produit/farine-a1"},
        {"id": "a2", "title": "Farine T65", "price": 1.09, "packaging": "1 kg"},
    ]}}
    scraper = IntermarcheScraper(settings, FakePool(capture()))
    products = scraper.parse_capture(capture(payloads=[("https://www.intermarche.com/api/search", payload)]))
    assert [(p.name, p.price, p.unit_price) for p in products] == [
        ("Farine de blé T45", 0.79, 0.79), ("Farine T65", 1.09, 1.09)]
    assert products[0].product_url == "https://www.intermarche.com/produit/farine-a1"


def test_parse_capture_falls_back_to_html_cards(settings):
    html = """
    <div data-testid="product-card-container">
      <a href="/p/huile-de-tournesol-3560070" title="Huile de tournesol">
        <img src="data:image/gif;base64,R0lG" srcset="https://cdn.carrefour.example/huile.jpg 1x">
        <h2 data-testid="product-card-title">Huile de tournesol</h2>
      </a>
      <p data-testid="product-card-brand">CARREFOUR CLASSIC'</p>
      <span data-testid="product-card-format">1 L</span>
      <span data-testid="product-card-price">1,79 €</span>
      <span data-testid="product-card-unit-price">1,79 € / L</span>
    </div>
    <div data-testid="product-card-container"><h2 data-testid="product-card-title">ab</h2></div>"""
    products = CarrefourScraper(settings, FakePool(capture())).parse_capture(capture(html))
    assert len(products) == 1
    oil = products[0]
    assert (oil.name, oil.brand, oil.price) == ("Huile de tournesol", "CARREFOUR CLASSIC'", 1.79)
    assert (oil.unit_price, oil.unit, oil.quantity) == (1.79, "L", "1 L")
    assert oil.image_url == "https://cdn.carrefour.example/huile.jpg"
    assert oil.product_url == "https://www.carrefour.fr/p/huile-de-tournesol-3560070"


@pytest.mark.parametrize(
    ("title", "html", "expected"),
    [
        ("Un instant…", "<html></html>", True),
        ("Just a moment...", "<html></html>", True),
        ("intermarche.com", '<script src="https://geo.captcha-delivery.com/captcha/"></script>', True),
        ("Résultats", "<html>" + "x" * 200_000 + "/cdn-cgi/challenge-platform/</html>", False),
        ("Huile - Carrefour", "<html><body>produits</body></html>", False),
    ],
)
def test_is_challenge_page(title, html, expected):
    assert is_challenge_page(title, html) is expected


async def test_challenge_page_raises_blocked(settings):
    scraper = CarrefourScraper(settings, FakePool(capture(title="Un instant…")))
    with pytest.raises(ScraperBlockedError):
        await scraper.search("huile", SearchContext())


async def test_location_is_required_before_any_browser_work(settings):
    pool = FakePool(capture())
    for scraper in (CoursesUScraper(settings, pool), IntermarcheScraper(settings, pool)):
        with pytest.raises(LocationRequiredError):
            await scraper.search("lait", SearchContext(postal_code=None))
    assert pool.calls == []


async def test_store_session_is_kept_per_postal_code(settings):
    pool = FakePool(capture())
    scraper = CoursesUScraper(settings, pool)
    await scraper.search("lait", SearchContext(postal_code="34000"))
    await scraper.search("lait", SearchContext(postal_code="75011"))
    paths = [call["storage_state"].name for call in pool.calls]
    assert paths == ["coursesu-34000.json", "coursesu-75011.json"]
    assert all(call["save_storage_state"] for call in pool.calls)
