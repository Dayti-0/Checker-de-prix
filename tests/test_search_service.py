"""Search orchestration: cache, single flight, retries, circuit breaker, basket."""

import asyncio

import pytest

from backend.models import BasketItemQuery
from backend.scrapers.base import LocationRequiredError, ScraperBlockedError, ScraperError
from backend.services.search import SearchService, clean_query, sort_products
from tests.conftest import FakeScraper, make_registry, make_settings, product

pytestmark = pytest.mark.anyio

OILS = [
    product("fake", "Huile de tournesol 1L", 2.49, id="fake:1"),
    product("fake", "Huile de tournesol bio 1L", 3.19, id="fake:2"),
    product("fake", "Thon à l'huile de tournesol", 1.89, id="fake:3"),
    product("fake", "Lessive liquide", 7.90, id="fake:4"),
]


def service(db, settings, *scrapers) -> SearchService:
    return SearchService(make_registry(*scrapers), db, settings)


async def test_results_are_filtered_and_sorted(db, settings):
    response = await service(db, settings, FakeScraper(products=OILS)).search("huile de tournesol")
    names = [p.name for p in response.results]
    # The searched item first (cheapest first), then products that merely contain it.
    assert names == ["Huile de tournesol 1L", "Huile de tournesol bio 1L", "Thon à l'huile de tournesol"]
    assert response.stores[0].status == "ok"
    assert response.stores[0].count == 3
    assert response.errors == []


async def test_second_search_is_served_from_cache(db, settings):
    scraper = FakeScraper(products=OILS)
    search = service(db, settings, scraper)
    first = await search.search("Huile de tournesol")
    second = await search.search("  huile   de TOURNESOL ")
    assert len(scraper.calls) == 1
    assert (first.stores[0].cached, second.stores[0].cached) == (False, True)
    assert [p.id for p in second.results] == [p.id for p in first.results]
    await search.search("huile de tournesol", refresh=True)
    assert len(scraper.calls) == 2


async def test_failures_are_not_cached(db, settings):
    scraper = FakeScraper(products=OILS, errors=[ScraperBlockedError("challenge")])
    search = service(db, settings, scraper)
    blocked = await search.search("huile")
    assert blocked.stores[0].status == "blocked"
    assert blocked.errors and blocked.errors[0].startswith("Fake : Le site bloque")
    search._breakers.clear()  # the store is reachable again
    ok = await search.search("huile")
    assert ok.stores[0].status == "ok"
    assert len(scraper.calls) == 2


async def test_empty_answers_use_the_short_ttl(db, tmp_path):
    settings = make_settings(tmp_path, empty_cache_ttl_seconds=0)
    scraper = FakeScraper(products=[])
    search = service(db, settings, scraper)
    first = await search.search("caviar")
    await search.search("caviar")
    assert first.stores[0].status == "empty"
    assert first.stores[0].message == "Aucun produit correspondant chez cette enseigne."
    assert len(scraper.calls) == 2  # TTL 0: not cached at all


async def test_concurrent_identical_searches_share_one_scrape(db, settings):
    scraper = FakeScraper(products=OILS, delay=0.05)
    search = service(db, settings, scraper)
    responses = await asyncio.gather(*(search.search("huile de tournesol") for _ in range(5)))
    assert len(scraper.calls) == 1
    assert all(len(r.results) == 3 for r in responses)


async def test_transient_errors_are_retried(db, settings):
    scraper = FakeScraper(products=OILS, errors=[ScraperError("HTTP 502"), RuntimeError("bug")])
    response = await service(db, settings, scraper).search("huile de tournesol")
    assert response.stores[0].status == "ok"
    assert len(scraper.calls) == 3
    stats = await db.run_stats("fake")
    assert (stats.runs, stats.successes, stats.last_status) == (3, 1, "ok")


async def test_blocked_is_not_retried_and_opens_the_breaker(db, settings):
    scraper = FakeScraper(products=OILS, errors=[ScraperBlockedError("challenge")])
    search = service(db, settings, scraper)
    await search.search("huile")
    assert len(scraper.calls) == 1
    is_open, _ = search.breaker_state("fake")
    assert is_open
    paused = await search.search("farine")
    assert len(scraper.calls) == 1  # the store is left alone during the cooldown
    assert paused.stores[0].status == "blocked"
    assert "Nouvel essai automatique dans 5 min." in paused.stores[0].message


async def test_repeated_errors_open_the_breaker_after_three_failures(db, tmp_path):
    settings = make_settings(tmp_path, scraper_retries=0)
    scraper = FakeScraper(errors=[ScraperError("down")] * 3)
    search = service(db, settings, scraper)
    for query in ("a1", "a2"):
        assert (await search.search(query)).stores[0].status == "error"
        assert not search.breaker_state("fake")[0]
    await search.search("a3")
    assert search.breaker_state("fake")[0]


async def test_postal_code_required(db, settings):
    scraper = FakeScraper(products=OILS, requires_location=True, location_sensitive=True)
    search = service(db, settings, scraper)
    response = await search.search("huile")
    assert response.stores[0].status == "location_required"
    assert scraper.calls == []
    with_code = await search.search("huile", postal_code="34000")
    assert with_code.stores[0].status == "ok"
    assert scraper.calls == [("huile", "34000")]


async def test_location_errors_do_not_open_the_breaker(db, settings):
    scraper = FakeScraper(products=OILS, requires_location=True, location_sensitive=True,
                          errors=[LocationRequiredError("no store near 00000")] * 4)
    search = service(db, settings, scraper)
    for _ in range(4):
        response = await search.search("huile", postal_code="00000", refresh=True)
        assert response.stores[0].status == "location_required"
    assert not search.breaker_state("fake")[0]


async def test_cache_is_per_location_for_location_sensitive_stores(db, settings):
    scraper = FakeScraper(products=OILS, location_sensitive=True)
    search = service(db, settings, scraper)
    await search.search("huile", postal_code="34000")
    await search.search("huile", postal_code="34000")
    await search.search("huile", postal_code="75011")
    assert [c[1] for c in scraper.calls] == ["34000", "75011"]


async def test_stream_yields_each_store_as_soon_as_it_answers(db, settings):
    fast = FakeScraper("rapide", products=[product("rapide", "Farine de blé", 0.89)])
    slow = FakeScraper("lent", products=[product("lent", "Farine de blé", 0.99)], delay=0.1)
    search = service(db, settings, slow, fast)
    order = [outcome.store async for outcome in search.stream("farine")]
    assert order == ["rapide", "lent"]
    response = await search.search("farine")
    assert [s.store for s in response.stores] == ["lent", "rapide"]  # registry order
    assert [p.store for p in response.results] == ["rapide", "lent"]  # cheapest first


async def test_unknown_stores_are_ignored(db, settings):
    search = service(db, settings, FakeScraper("aldi"), FakeScraper("carrefour"))
    assert [s.key for s in search.resolve_scrapers([" Aldi ", "inconnu"])] == ["aldi"]
    assert len(search.resolve_scrapers(None)) == 2


async def test_price_history_is_recorded(db, settings):
    await service(db, settings, FakeScraper(products=OILS)).search("huile de tournesol")
    rows = await db.get_price_history("fake:1")
    assert [(r["price"], r["location"]) for r in rows] == [(2.49, "")]


async def test_compare_basket(db, settings):
    aldi = FakeScraper("aldi", behaviour=lambda q, _ctx: {
        "huile de tournesol": [product("aldi", "Huile de tournesol", 1.99, id="aldi:1")],
        "farine": [product("aldi", "Farine", 0.69, id="aldi:2"),
                   product("aldi", "Farine", 0.49, id="aldi:3", in_stock=False)],
    }.get(q.lower(), []))
    carrefour = FakeScraper("carrefour", behaviour=lambda q, _ctx: {
        "huile de tournesol": [product("carrefour", "Huile de tournesol", 1.79, id="c:1")],
    }.get(q.lower(), []))
    blocked = FakeScraper("intermarche", errors=[ScraperBlockedError("challenge")] * 2)
    search = service(db, settings, aldi, carrefour, blocked)
    basket = await search.compare_basket(
        [BasketItemQuery(query="Huile de tournesol", quantity=2), BasketItemQuery(query="Farine")],
        stores=None, postal_code=None,
    )
    totals = {t.store: t for t in basket.stores}
    assert basket.items == 2
    assert (totals["aldi"].total, totals["aldi"].found, totals["aldi"].missing) == (4.67, 2, [])
    assert (totals["carrefour"].total, totals["carrefour"].missing) == (3.58, ["Farine"])
    assert (totals["intermarche"].status, totals["intermarche"].total) == ("blocked", None)
    # A complete basket beats a cheaper incomplete one.
    assert basket.cheapest_store == "aldi"


def test_clean_query_and_sorting():
    assert clean_query("  huile\tde\ntournesol\x00 ") == "huile de tournesol"
    assert len(clean_query("a" * 500)) == 100
    unpriced = product(name="Huile", price=None)
    cheap = product(name="Huile", price=1.0)
    unpriced.relevance = cheap.relevance = 1.0
    assert sort_products([unpriced, cheap]) == [cheap, unpriced]
