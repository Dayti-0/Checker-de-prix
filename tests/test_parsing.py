"""Price, quantity and product extraction helpers."""

import pytest

from backend.models import ScrapedProduct
from backend.scrapers.parsing import (
    absolute_url,
    compute_unit_price,
    dedupe_products,
    extract_embedded_json,
    format_quantity,
    iter_product_dicts,
    normalize_unit,
    parse_price,
    parse_quantity,
    parse_unit_price,
    product_from_dict,
    products_from_jsonld,
)

COMMON = {"store": "shop", "store_name": "Shop", "base_url": "https://shop.example"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2,49 €", 2.49),
        ("2.49€", 2.49),
        ("3€49", 3.49),
        ("3 € 49", 3.49),
        ("1 299,00 €", 1299.0),
        ("Prix : 12,5 €", 12.5),
        ("0,99", 0.99),
        ("5 €", 5.0),
        (1.79, 1.79),
        (3, 3.0),
        ("", None),
        (None, None),
        (True, None),
        (0, None),
        ("Gratuit", None),
        ("Le 2ème à -50%", None),
        ("-30 %", None),
        ("1,5L", None),
    ],
)
def test_parse_price(text, expected):
    assert parse_price(text) == expected


def test_parse_price_prefers_number_next_to_euro_sign():
    assert parse_price("Lot de 2 : 4,98 €") == 4.98


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1KG", (1.0, "kg")),
        ("200g", (0.2, "kg")),
        ("250 G", (0.25, "kg")),
        ("1,5 L", (1.5, "L")),
        ("75 cl", (0.75, "L")),
        ("330 ml", (0.33, "L")),
        ("6 x 1,5 L", (9.0, "L")),
        ("4X250G", (1.0, "kg")),
        ("125 g x 4", (0.5, "kg")),
        ("x6", (6.0, "unité")),
        ("12 oeufs", (12.0, "unité")),
        ("Le paquet", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_quantity(text, expected):
    result = parse_quantity(text)
    if expected is None:
        assert result is None
    else:
        assert result is not None
        assert result[1] == expected[1]
        assert result[0] == pytest.approx(expected[0])


@pytest.mark.parametrize(
    ("amount", "unit", "expected"),
    [
        (0.25, "kg", "250 g"),
        (1.0, "kg", "1 kg"),
        (1.5, "kg", "1,5 kg"),
        (0.75, "L", "75 cl"),
        (0.33, "L", "33 cl"),
        (1.5, "L", "1,5 L"),
        (6.0, "unité", "6 unités"),
        (1.0, "unité", "1 unité"),
    ],
)
def test_format_quantity(amount, unit, expected):
    assert format_quantity(amount, unit) == expected


@pytest.mark.parametrize(
    ("label", "expected"),
    [("KG", "kg"), ("kilo", "kg"), ("L", "L"), ("litre", "L"), ("pièce", "unité"), ("u", "unité"),
     ("boîte", None), (None, None)],
)
def test_normalize_unit(label, expected):
    assert normalize_unit(label) == expected


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("2,50 €/kg", (2.5, "kg")),
        ("1,62 € / L", (1.62, "L")),
        ("KG = 0.65", (0.65, "kg")),
        ("1,20 €/100 g", (12.0, "kg")),
        ("soit 0,41 € le l", (0.41, "L")),
        ("0,35 € / pièce", (0.35, "unité")),
        ("Prix au kg : 9,78 €", (9.78, "kg")),
        ("9,78 €", None),
        ("", None),
    ],
)
def test_parse_unit_price(label, expected):
    assert parse_unit_price(label) == expected


def test_compute_unit_price():
    assert compute_unit_price(2.99, "250 g") == (11.96, "kg")
    assert compute_unit_price(7.49, "5 L") == (1.5, "L")
    assert compute_unit_price(None, "1 kg") is None
    assert compute_unit_price(1.0, "le sachet") is None


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("/p/huile-123", "https://shop.example/p/huile-123"),
        ("https://cdn.example/img.jpg", "https://cdn.example/img.jpg"),
        ("//cdn.example/img.jpg", "https://cdn.example/img.jpg"),
        ("javascript:alert(1)", None),
        ("data:image/png;base64,AAAA", None),
        ("#top", None),
        ("", None),
        (None, None),
    ],
)
def test_absolute_url(href, expected):
    assert absolute_url(href, "https://shop.example") == expected


def test_product_from_dict_nested_api_shape():
    item = {
        "id": 123,
        "title": "Huile de tournesol",
        "brand": {"name": "Lesieur"},
        "price": {"value": 2.95, "currency": "EUR"},
        "oldPrice": "3,49 €",
        "packaging": "1 L",
        "images": [{"url": "/media/huile.jpg"}],
        "url": "/p/huile-de-tournesol-123",
        "available": True,
    }
    found = product_from_dict(item, **COMMON)
    assert found is not None
    assert found.id == "shop:123"
    assert found.name == "Huile de tournesol"
    assert found.brand == "Lesieur"
    assert found.price == 2.95
    assert found.original_price == 3.49
    assert (found.unit_price, found.unit) == (2.95, "L")
    assert found.product_url == "https://shop.example/p/huile-de-tournesol-123"
    assert found.in_stock is True


def test_product_from_dict_rejects_items_without_name():
    assert product_from_dict({"price": 1.0}, **COMMON) is None


def test_iter_product_dicts_finds_products_deep_in_state():
    state = {"props": {"pageProps": {"search": {"results": {"items": [
        {"name": "Farine de blé", "price": 0.79, "sku": "a"},
        {"name": "Farine T65", "price": 1.09, "sku": "b"},
    ]}, "facets": [{"label": "Marque", "count": 3}]}}}}
    names = [p["name"] for p in iter_product_dicts(state)]
    assert names == ["Farine de blé", "Farine T65"]


def test_products_from_jsonld_item_list():
    html = """<html><head><script type="application/ld+json">
    {"@context": "https://schema.org", "@type": "ItemList", "itemListElement": [
      {"@type": "ListItem", "position": 1, "item": {"@type": "Product", "name": "Café moulu 250 g",
        "brand": {"@type": "Brand", "name": "Carte Noire"}, "sku": "987",
        "image": "https://cdn.example/cafe.jpg", "url": "/p/cafe-987",
        "offers": {"@type": "Offer", "price": "3.15", "priceCurrency": "EUR"}}}
    ]}
    </script><script type="application/ld+json">{broken json</script></head></html>"""
    jsonld, states = extract_embedded_json(html)
    assert states == []
    products = products_from_jsonld(jsonld, **COMMON)
    assert len(products) == 1
    cafe = products[0]
    assert (cafe.name, cafe.brand, cafe.price) == ("Café moulu 250 g", "Carte Noire", 3.15)
    assert (cafe.unit_price, cafe.unit) == (12.6, "kg")  # derived from "250 g" in the name
    assert cafe.product_url == "https://shop.example/p/cafe-987"


def test_extract_embedded_json_reads_app_state():
    html = """<script id="__NEXT_DATA__" type="application/json">{"props": {"a": 1}}</script>
    <script>window.__INITIAL_STATE__ = {"products": [{"name": "Lait"}]};</script>"""
    jsonld, states = extract_embedded_json(html)
    assert jsonld == []
    assert {"props": {"a": 1}} in states
    assert {"products": [{"name": "Lait"}]} in states


def test_dedupe_keeps_richest_entry():
    poor = ScrapedProduct(store="s", store_name="S", name="Lait", price=0.99,
                          product_url="https://s.example/lait")
    rich = ScrapedProduct(store="s", store_name="S", name="Lait", price=0.99, brand="Lactel",
                          image_url="https://s.example/lait.jpg", product_url="https://s.example/lait")
    other = ScrapedProduct(store="s", store_name="S", name="Beurre", price=2.1)
    assert dedupe_products([poor, other, rich]) == [rich, other]
