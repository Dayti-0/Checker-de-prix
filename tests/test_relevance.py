"""Query/product matching and ranking."""

import pytest

from backend.services.relevance import (
    EXACT,
    filter_relevant,
    keywords,
    normalize,
    normalize_query,
    score,
    stem,
)
from backend.services.search import clean_query, sort_products
from tests.conftest import product


def test_normalize_and_keywords():
    assert normalize("Crème Brûlée") == "creme brulee"
    assert normalize("Œufs") == "oeufs"
    assert keywords("Huile de tournesol") == ["huile", "tournesol"]
    assert keywords("les tomates") == ["tomate"]
    assert stem("eaux") == "eau"
    assert stem("animaux") == "animal"
    assert normalize_query("  Lait   DEMI-écrémé ") == "lait demi ecreme"


@pytest.mark.parametrize(
    ("name", "brand", "query", "expected"),
    [
        ("Huile de tournesol", None, "huile de tournesol", 1.0),
        ("Bouteille d'huile de tournesol 1 L", None, "huile tournesol", 1.0),  # container word skipped
        ("Huile de tournesol", "Lesieur", "lesieur huile", 1.0),
        ("Sardines à l'huile de tournesol", None, "huile de tournesol", EXACT),
        ("Tomates cerises", None, "tomate", 1.0),
        ("Eau minérale naturelle", None, "eau", 1.0),
        ("Gâteau au chocolat", None, "eau", 0.0),  # whole words only
        ("Chocolat noir 70 %", None, "choco", 1.0),  # prefix match (4+ letters)
        ("Huile d'olive", None, "huile de tournesol", 0.4),
        ("Lait demi-écrémé", None, "huile de tournesol", 0.0),
    ],
)
def test_score(name, brand, query, expected):
    assert score(product(name=name, brand=brand), query) == pytest.approx(expected)


def test_score_query_without_keywords():
    assert score(product(name="M&M's peanut"), "M&M's") == 1.0
    assert score(product(name="Twix"), "M&M's") == 0.0


def test_filter_relevant_keeps_exact_matches_only():
    products = [
        product(name="Huile de tournesol", price=1.62),
        product(name="Sardines à l'huile de tournesol", price=1.29),
        product(name="Huile d'olive", price=6.5),
        product(name="Sucre en poudre", price=1.1),
    ]
    kept, approximate = filter_relevant(products, "huile de tournesol")
    assert [p.name for p in kept] == ["Huile de tournesol", "Sardines à l'huile de tournesol"]
    assert approximate is False


def test_filter_relevant_falls_back_to_partial_matches():
    products = [product(name="Huile d'olive"), product(name="Sucre en poudre")]
    kept, approximate = filter_relevant(products, "huile de tournesol")
    assert [p.name for p in kept] == ["Huile d'olive"]
    assert approximate is True


def test_sort_puts_the_searched_item_first_then_cheapest():
    products = [
        product(name="Sardines à l'huile de tournesol", price=1.29),
        product(name="Huile de tournesol 5 L", price=7.49),
        product(name="Huile de tournesol", price=1.62),
        product(name="Huile de tournesol bio", price=None),
    ]
    kept, _ = filter_relevant(products, "huile de tournesol")
    ordered = [p.name for p in sort_products(kept)]
    assert ordered == ["Huile de tournesol", "Huile de tournesol 5 L", "Huile de tournesol bio",
                       "Sardines à l'huile de tournesol"]


def test_clean_query():
    assert clean_query("  huile\tde\n tournesol  ") == "huile de tournesol"
    assert clean_query("lait\x00\x07") == "lait"
    assert len(clean_query("a" * 500)) == 100
