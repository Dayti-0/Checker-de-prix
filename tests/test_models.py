"""Validation of scraped (untrusted) data and of API inputs."""

import pytest
from pydantic import ValidationError

from backend.models import BasketCompareRequest, LocationConfig, ScrapedProduct


def make(**values) -> ScrapedProduct:
    return ScrapedProduct(store="shop", store_name="Shop", **{"name": "Lait", **values})


@pytest.mark.parametrize(("raw", "expected"), [(1.234, 1.23), ("2.5", 2.5), (0, None), (-1, None),
                                                (25_000, None), ("abc", None), (float("nan"), None)])
def test_prices_are_sanitized(raw, expected):
    assert make(price=raw).price == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://shop.example/p/1", "https://shop.example/p/1"),
        ("//cdn.shop.example/i.jpg", "https://cdn.shop.example/i.jpg"),
        ("javascript:alert(1)", ""),
        ("data:text/html,<script>", ""),
        ("/relative/path", ""),
        (None, ""),
    ],
)
def test_only_http_urls_are_kept(url, expected):
    assert make(product_url=url).product_url == expected
    assert make(image_url=url).image_url == (expected or None)


def test_strike_price_is_kept_only_when_higher():
    assert make(price=2.99, original_price=3.29).original_price == 3.29
    assert make(price=2.99, original_price=2.99).original_price is None
    assert make(price=None, original_price=3.29).original_price is None


def test_unit_requires_unit_price():
    assert make(unit="kg").unit is None
    assert make(unit="kg", unit_price=2.5).unit == "kg"


def test_text_is_normalized_and_name_required():
    assert make(name="  Lait \n demi-écrémé ").name == "Lait demi-écrémé"
    with pytest.raises(ValidationError):
        make(name="   ")


def test_default_id_is_stable():
    first = make(product_url="https://shop.example/p/1")
    second = make(product_url="https://shop.example/p/1", price=1.0)
    assert first.id == second.id
    assert first.id.startswith("shop:")
    assert make(name="Beurre").id != make(name="Lait").id


def test_postal_codes_are_validated():
    assert LocationConfig(postal_code=" 34000 ").postal_code == "34000"
    with pytest.raises(ValidationError):
        LocationConfig(postal_code="3400")
    with pytest.raises(ValidationError):
        BasketCompareRequest(items=[{"query": "lait"}], postal_code="ABCDE")
    assert BasketCompareRequest(items=[{"query": "lait"}], postal_code="").postal_code is None


def test_basket_request_limits():
    with pytest.raises(ValidationError):
        BasketCompareRequest(items=[])
    with pytest.raises(ValidationError):
        BasketCompareRequest(items=[{"query": "lait", "quantity": 0}])
    with pytest.raises(ValidationError):
        BasketCompareRequest(items=[{"query": "lait"}] * 31)
