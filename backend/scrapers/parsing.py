"""Pure parsing helpers shared by every scraper.

Nothing in this module touches the network or a browser, so all of it is
covered by fast unit tests (see ``tests/test_parsing.py``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from backend.models import ScrapedProduct, Unit, _safe_url

# ---------------------------------------------------------------------------
# Prices
# ---------------------------------------------------------------------------

_SPACES = re.compile(r"[\s   ]+")
# "3€49" (euros and cents around the euro sign)
_EURO_SPLIT = re.compile(r"(?<![\d.,])(\d{1,4})\s*€\s*(\d{2})(?!\d)")
# "1 299,00" or "1.299,00" (thousands separator + decimal comma)
_THOUSANDS = re.compile(r"(?<![\d.,])(\d{1,3}(?:[ .]\d{3})+),(\d{1,2})(?![\d%])")
# "12,99" / "12.99" / "12" — not followed by % (discounts) nor by letters ("2ème")
_SIMPLE = re.compile(r"(?<![\d.,])(\d+)(?:[.,](\d{1,2}))?(?![\d%a-zA-Zéèêà]|[.,]\d|\s*%)")


def parse_price(text: Any) -> float | None:
    """Parse a French formatted price ("2,49 €", "3€49", "1 299,00") to a float."""
    if text is None:
        return None
    if isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return float(text) if text > 0 else None
    text = _SPACES.sub(" ", str(text)).strip()
    if not text:
        return None
    match = _EURO_SPLIT.search(text)
    if match:
        return float(f"{match.group(1)}.{match.group(2)}")
    match = _THOUSANDS.search(text)
    if match:
        integer = re.sub(r"[ .]", "", match.group(1))
        return float(f"{integer}.{match.group(2)}")
    # Prefer a number written next to the euro sign when there is one.
    euro_pos = text.find("€")
    candidates = list(_SIMPLE.finditer(text))
    if not candidates:
        return None
    if euro_pos >= 0:
        candidates.sort(key=lambda m: min(abs(m.end() - euro_pos), abs(m.start() - euro_pos)))
    best = candidates[0]
    value = float(f"{best.group(1)}.{best.group(2) or '0'}")
    return value if value > 0 else None


def format_price(value: float) -> str:
    return f"{value:.2f}".replace(".", ",") + " €"


# ---------------------------------------------------------------------------
# Quantities and unit prices
# ---------------------------------------------------------------------------

_UNIT_FACTORS: dict[str, tuple[float, Unit]] = {
    "kg": (1.0, "kg"),
    "kilo": (1.0, "kg"),
    "kilos": (1.0, "kg"),
    "kilogramme": (1.0, "kg"),
    "kilogrammes": (1.0, "kg"),
    "g": (0.001, "kg"),
    "gr": (0.001, "kg"),
    "gramme": (0.001, "kg"),
    "grammes": (0.001, "kg"),
    "mg": (0.000001, "kg"),
    "l": (1.0, "L"),
    "litre": (1.0, "L"),
    "litres": (1.0, "L"),
    "dl": (0.1, "L"),
    "cl": (0.01, "L"),
    "ml": (0.001, "L"),
}
_COUNT_ALT = (r"pi[eè]ces?|pcs?|unit[ée]s?|u|sachets?|capsules?|dosettes?|rouleaux?|oeufs?|œufs?"
              r"|tablettes?|portions?|bouteilles?|canettes?|briques?|pots?|bo[iî]tes?")
_UNIT_ALT = r"kg|kilos?|kilogrammes?|grammes?|gr|g|mg|litres?|l|dl|cl|ml"
_COUNT_WORDS = rf"(?:{_COUNT_ALT})"
_NUM = r"(\d+(?:[.,]\d+)?)"
_UNIT_RE = rf"({_UNIT_ALT})"
_MULTI_QTY = re.compile(rf"(\d+)\s*[x×*]\s*{_NUM}\s*{_UNIT_RE}\b", re.IGNORECASE)
_MULTI_QTY_REV = re.compile(rf"{_NUM}\s*{_UNIT_RE}\s*[x×*]\s*(\d+)\b", re.IGNORECASE)
_SINGLE_QTY = re.compile(rf"(?<![\d.,]){_NUM}\s*{_UNIT_RE}\b", re.IGNORECASE)
_COUNT_QTY = re.compile(
    rf"(?:\b(?:lot|pack|paquet|bo[iî]te|sachet)\s+de\s+(\d+)\b|\b[x×]\s*(\d+)\b|\b(\d+)\s*{_COUNT_WORDS}\b)",
    re.IGNORECASE,
)


def _to_float(number: str) -> float:
    return float(number.replace(",", "."))


def parse_quantity(text: str | None) -> tuple[float, Unit] | None:
    """Parse a package size into (amount, unit) with unit in kg, L or unité.

    "1KG" → (1, kg); "200g" → (0.2, kg); "6 x 1,5 L" → (9, L); "x6" → (6, unité)
    """
    if not text:
        return None
    text = _SPACES.sub(" ", text)
    match = _MULTI_QTY.search(text)
    if match:
        count, amount, unit = int(match.group(1)), _to_float(match.group(2)), match.group(3)
        factor, base = _UNIT_FACTORS[unit.lower()]
        return count * amount * factor, base
    match = _MULTI_QTY_REV.search(text)
    if match:
        amount, unit, count = _to_float(match.group(1)), match.group(2), int(match.group(3))
        factor, base = _UNIT_FACTORS[unit.lower()]
        return count * amount * factor, base
    match = _SINGLE_QTY.search(text)
    if match:
        amount, unit = _to_float(match.group(1)), match.group(2)
        factor, base = _UNIT_FACTORS[unit.lower()]
        if amount > 0:
            return amount * factor, base
    match = _COUNT_QTY.search(text)
    if match:
        count = next(int(g) for g in match.groups() if g)
        if count > 0:
            return float(count), "unité"
    return None


def format_quantity(amount: float, unit: Unit) -> str:
    def num(value: float) -> str:
        return f"{value:.3f}".rstrip("0").rstrip(".").replace(".", ",")

    if unit == "kg":
        return f"{num(amount * 1000)} g" if amount < 1 else f"{num(amount)} kg"
    if unit == "L":
        if amount < 1:
            cl = amount * 100
            return f"{num(cl)} cl" if abs(cl - round(cl)) < 1e-9 else f"{num(amount * 1000)} ml"
        return f"{num(amount)} L"
    return f"{num(amount)} unité" + ("s" if amount > 1 else "")


def normalize_unit(label: str | None) -> Unit | None:
    if not label:
        return None
    label = label.strip().lower().rstrip(".")
    if label in ("kg", "kilo", "kilogramme", "1kg"):
        return "kg"
    if label in ("l", "litre", "1l", "lt"):
        return "L"
    if label in ("u", "unité", "unite", "pièce", "piece", "pce", "pc", "unit", "each"):
        return "unité"
    return None


_UNIT_PRICE_PER = re.compile(
    rf"(?:/|\ble\b|\bla\b|\bau\b|\bpar\b|=)\s*(?:(\d+)\s*)?({_UNIT_ALT}|{_COUNT_ALT})\b",
    re.IGNORECASE,
)
_UNIT_PRICE_LEADING = re.compile(rf"^\s*(?:prix\s+(?:au|à\s+la|par)\s+)?{_UNIT_RE}\s*[=:]", re.IGNORECASE)


def parse_unit_price(text: str | None) -> tuple[float, Unit] | None:
    """Parse a unit-price label: "2,50 €/kg", "KG = 0.65", "1,20 €/100 g"…"""
    if not text:
        return None
    text = _SPACES.sub(" ", text).strip()
    price = parse_price(text)
    if price is None:
        return None
    unit_label: str | None = None
    per_amount = 1.0
    match = _UNIT_PRICE_LEADING.search(text)
    if match:
        unit_label = match.group(1)
    else:
        match = _UNIT_PRICE_PER.search(text)
        if match:
            per_amount = float(match.group(1)) if match.group(1) else 1.0
            unit_label = match.group(2)
    if not unit_label:
        return None
    unit_label = unit_label.lower()
    if unit_label in _UNIT_FACTORS:
        factor, base = _UNIT_FACTORS[unit_label]
        quantity_in_base = per_amount * factor
        if quantity_in_base <= 0:
            return None
        return round(price / quantity_in_base, 2), base
    return round(price / per_amount, 2), "unité"


def compute_unit_price(price: float | None, quantity: str | None) -> tuple[float, Unit] | None:
    """Derive a unit price from the price and the package size."""
    if price is None:
        return None
    parsed = parse_quantity(quantity)
    if not parsed:
        return None
    amount, unit = parsed
    if amount <= 0:
        return None
    return round(price / amount, 2), unit


def format_unit_price(value: float, unit: Unit) -> str:
    return f"{format_price(value)}/{unit}"


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------


def absolute_url(href: Any, base_url: str) -> str | None:
    if not href or not isinstance(href, str):
        return None
    href = href.strip()
    if href.lower().startswith(("javascript:", "data:", "mailto:", "tel:", "#")):
        return None
    return _safe_url(urljoin(base_url, href))


# ---------------------------------------------------------------------------
# Generic JSON product discovery
# ---------------------------------------------------------------------------

NAME_KEYS = ("name", "title", "label", "designation", "libelle", "productName",
             "displayName", "nom", "shortName")
PRICE_KEYS = ("price", "prix", "currentPrice", "sellingPrice", "salePrice", "finalPrice",
              "displayPrice", "formattedPrice", "priceValue", "amount", "offerPrice",
              "priceWithTaxes", "priceTtc")
UNIT_PRICE_KEYS = ("pricePerUnit", "unitPrice", "pricePerKg", "price_per_unit", "perUnitPrice",
                   "unitPriceLabel", "pricePerUnitLabel", "perUnitLabel", "referencePrice",
                   "basePrice", "prixUnitaire", "prixAuKilo", "prixParUnite")
OLD_PRICE_KEYS = ("oldPrice", "strikePrice", "strikethroughPrice", "originalPrice",
                  "regularPrice", "crossedPrice", "previousPrice", "listPrice", "wasPrice")
BRAND_KEYS = ("brand", "brandName", "marque", "manufacturer")
QUANTITY_KEYS = ("packaging", "quantity", "format", "size", "conditionnement", "contenance",
                 "netContent", "weight", "packSize", "capacity", "salesUnit")
IMAGE_KEYS = ("image", "imageUrl", "image_url", "img", "thumbnail", "thumbnailUrl", "picture",
              "images", "media", "medias", "photo", "visual", "mainImage")
URL_KEYS = ("url", "productUrl", "canonicalUrl", "href", "link", "seoUrl", "uri", "slug")
ID_KEYS = ("id", "sku", "ean", "gtin", "productId", "code", "reference", "objectID")
_WRAPPER_KEYS = ("product", "attributes", "item", "productData", "data")

_MAX_NODES = 60_000


def _first_string(item: dict, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            for sub in ("name", "label", "value", "text", "title"):
                sub_value = value.get(sub)
                if isinstance(sub_value, str) and sub_value.strip():
                    return sub_value.strip()
    return None


def _price_from_value(value: Any, depth: int = 0) -> float | None:
    if value is None or isinstance(value, bool) or depth > 3:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    if isinstance(value, str):
        return parse_price(value)
    if isinstance(value, dict):
        if "centAmount" in value and isinstance(value["centAmount"], (int, float)):
            return value["centAmount"] / 100
        for key in ("value", "amount", "price", "current", "priceValue", "sellingPrice",
                    "formattedValue", "formatted", "display", "withTax", "ttc", "unitPrice"):
            found = _price_from_value(value.get(key), depth + 1)
            if found is not None:
                return found
        return None
    if isinstance(value, list) and value:
        return _price_from_value(value[0], depth + 1)
    return None


def _image_from_value(value: Any, depth: int = 0) -> str | None:
    if value is None or depth > 3:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        for key in ("url", "src", "href", "large", "medium", "small", "original", "uri",
                    "contentUrl", "link"):
            found = _image_from_value(value.get(key), depth + 1)
            if found:
                return found
        return None
    if isinstance(value, list):
        for element in value[:3]:
            found = _image_from_value(element, depth + 1)
            if found:
                return found
    return None


def _flatten_wrappers(item: dict) -> dict:
    """Merge nested wrappers such as {"attributes": {...}} or {"product": {...}}."""
    merged = dict(item)
    for key in _WRAPPER_KEYS:
        inner = item.get(key)
        if isinstance(inner, dict):
            for inner_key, inner_value in inner.items():
                merged.setdefault(inner_key, inner_value)
    return merged


def looks_like_product(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    flat = _flatten_wrappers(item)
    if not _first_string(flat, NAME_KEYS):
        return False
    return any(_price_from_value(flat.get(k)) is not None for k in PRICE_KEYS) or any(
        flat.get(k) for k in ("offers", "prices", "pricing", "offer")
    )


def iter_product_dicts(data: Any) -> Iterator[dict]:
    """Yield every dict that looks like a product record inside a JSON document."""
    stack: list[Any] = [data]
    seen = 0
    while stack and seen < _MAX_NODES:
        node = stack.pop()
        seen += 1
        if isinstance(node, list):
            dicts = [element for element in node if isinstance(element, dict)]
            if dicts and sum(looks_like_product(d) for d in dicts) >= max(1, len(dicts) // 2):
                for element in dicts:
                    if looks_like_product(element):
                        yield element
                continue
            stack.extend(reversed(node))
        elif isinstance(node, dict):
            stack.extend(reversed(list(node.values())))


def _deep_find(value: Any, keys: tuple[str, ...], max_depth: int = 5) -> Any:
    """Breadth-first search for the first non-empty value stored under ``keys``."""
    level = [value]
    for _ in range(max_depth):
        next_level: list[Any] = []
        for node in level:
            if isinstance(node, dict):
                for key in keys:
                    if node.get(key) not in (None, "", [], {}):
                        return node[key]
                next_level.extend(v for v in node.values() if isinstance(v, (dict, list)))
            elif isinstance(node, list):
                next_level.extend(v for v in node[:5] if isinstance(v, (dict, list)))
        level = next_level
        if not level:
            break
    return None


def _offer_containers(flat: dict) -> list[Any]:
    return [flat[k] for k in ("offers", "offer", "pricing", "prices") if flat.get(k)]


def _resolve_price(flat: dict) -> float | None:
    for key in PRICE_KEYS:
        price = _price_from_value(flat.get(key))
        if price is not None:
            return price
    for container in _offer_containers(flat):
        price = _price_from_value(_deep_find(container, PRICE_KEYS + ("lowPrice",)))
        if price is not None:
            return price
    return None


def _resolve_unit_price(flat: dict) -> tuple[float | None, Unit | None, str | None]:
    containers = [flat]
    for container_key in ("price", "pricing", "prices", "offer", "offers"):
        container = flat.get(container_key)
        if isinstance(container, list) and container:
            container = container[0]
        if isinstance(container, dict):
            containers.append(container)
            nested = _deep_find(container, ("price",), max_depth=4)
            if isinstance(nested, dict):
                containers.append(nested)
    for container in containers:
        for key in UNIT_PRICE_KEYS:
            value = container.get(key)
            if value in (None, "", [], {}):
                continue
            if isinstance(value, list):
                value = value[0]
            if isinstance(value, str):
                parsed = parse_unit_price(value)
                if parsed:
                    return parsed[0], parsed[1], value
                continue
            if isinstance(value, dict):
                label = _first_string(value, ("label", "formatted", "text", "display"))
                amount = _price_from_value(value)
                unit = normalize_unit(
                    _first_string(value, ("unit", "unitOfMeasure", "measure", "scale",
                                          "basePriceScale", "per"))
                )
                if amount and unit:
                    return amount, unit, label
                if label:
                    parsed = parse_unit_price(label)
                    if parsed:
                        return parsed[0], parsed[1], label
                continue
            if isinstance(value, (int, float)) and value > 0:
                unit = normalize_unit(
                    _first_string(container, ("unit", "unitOfMeasure", "measureUnit",
                                              "pricePerUnitUnit"))
                )
                if unit:
                    return float(value), unit, None
    return None, None, None


def product_from_dict(item: dict, *, store: str, store_name: str,
                      base_url: str) -> ScrapedProduct | None:
    """Map a loosely structured product dict (API, Next.js data…) to a product."""
    flat = _flatten_wrappers(item)
    name = _first_string(flat, NAME_KEYS)
    if not name:
        return None
    price = _resolve_price(flat)
    unit_price, unit, unit_label = _resolve_unit_price(flat)
    quantity = _first_string(flat, QUANTITY_KEYS)
    if quantity and len(quantity) > 40:
        quantity = None
    if unit_price is None:
        derived = compute_unit_price(price, quantity) or compute_unit_price(price, name)
        if derived:
            unit_price, unit = derived
    original_price = None
    for key in OLD_PRICE_KEYS:
        original_price = _price_from_value(flat.get(key))
        if original_price:
            break
    image = None
    for key in IMAGE_KEYS:
        image = _image_from_value(flat.get(key))
        if image:
            break
    url = None
    for key in URL_KEYS:
        value = flat.get(key)
        if isinstance(value, str) and value.strip():
            url = absolute_url(value if key != "slug" or value.startswith("/") else f"/{value}",
                               base_url)
            if url:
                break
    product_id = None
    for key in ID_KEYS:
        value = flat.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            product_id = f"{store}:{value}"
            break
    available = flat.get("available", flat.get("isAvailable", flat.get("inStock")))
    try:
        return ScrapedProduct(
            id=product_id or "",
            store=store,
            store_name=store_name,
            name=name,
            brand=_first_string(flat, BRAND_KEYS),
            price=price,
            unit_price=unit_price,
            unit=unit,
            price_per_unit=unit_label,
            quantity=quantity,
            original_price=original_price,
            image_url=absolute_url(image, base_url) if image else None,
            product_url=url or "",
            in_stock=available if isinstance(available, bool) else None,
        )
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# JSON-LD (schema.org) and embedded application state
# ---------------------------------------------------------------------------


def _jsonld_nodes(data: Any) -> Iterator[dict]:
    if isinstance(data, list):
        for element in data:
            yield from _jsonld_nodes(element)
    elif isinstance(data, dict):
        if "@graph" in data:
            yield from _jsonld_nodes(data["@graph"])
        yield data
        if data.get("@type") == "ItemList" or "itemListElement" in data:
            for element in data.get("itemListElement") or []:
                if isinstance(element, dict):
                    yield from _jsonld_nodes(element.get("item", element))


def products_from_jsonld(documents: list[Any], *, store: str, store_name: str,
                         base_url: str) -> list[ScrapedProduct]:
    products: list[ScrapedProduct] = []
    for document in documents:
        for node in _jsonld_nodes(document):
            node_type = node.get("@type")
            types = node_type if isinstance(node_type, list) else [node_type]
            if "Product" not in types:
                continue
            offers = node.get("offers")
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            item = {
                "name": node.get("name"),
                "brand": node.get("brand"),
                "image": node.get("image"),
                "url": node.get("url") or (offers or {}).get("url"),
                "sku": node.get("sku") or node.get("gtin13") or node.get("gtin"),
                "price": (offers or {}).get("price") or (offers or {}).get("lowPrice"),
                "size": node.get("size") or node.get("weight"),
            }
            product = product_from_dict(item, store=store, store_name=store_name,
                                        base_url=base_url)
            if product:
                products.append(product)
    return products


def extract_embedded_json(html: str) -> tuple[list[Any], list[Any]]:
    """Return (json_ld_documents, app_state_documents) embedded in a page."""
    soup = BeautifulSoup(html, "html.parser")
    jsonld: list[Any] = []
    states: list[Any] = []
    for script in soup.find_all("script"):
        content = script.string or script.get_text() or ""
        if not content.strip():
            continue
        script_type = (script.get("type") or "").lower()
        script_id = script.get("id") or ""
        if script_type == "application/ld+json":
            try:
                jsonld.append(json.loads(content))
            except json.JSONDecodeError:
                continue
        elif script_id in ("__NEXT_DATA__", "__NUXT_DATA__") or script_type == "application/json":
            try:
                states.append(json.loads(content))
            except json.JSONDecodeError:
                continue
        else:
            match = re.search(
                r"window\.(?:__INITIAL_STATE__|__PRELOADED_STATE__|__NUXT__|__APOLLO_STATE__)\s*=\s*(\{.*\})\s*;?\s*$",
                content,
                re.S,
            )
            if match:
                try:
                    states.append(json.loads(match.group(1)))
                except json.JSONDecodeError:
                    continue
    return jsonld, states


def dedupe_products(products: list[ScrapedProduct]) -> list[ScrapedProduct]:
    """Drop duplicates (same URL, or same name + price), keeping the richest entry."""
    best: dict[str, ScrapedProduct] = {}
    order: list[str] = []
    for product in products:
        key = product.product_url or f"{product.name.lower()}|{product.price}"
        current = best.get(key)
        if current is None:
            best[key] = product
            order.append(key)
        elif _richness(product) > _richness(current):
            best[key] = product
    return [best[key] for key in order]


def _richness(product: ScrapedProduct) -> int:
    return sum(
        value is not None and value != ""
        for value in (product.price, product.unit_price, product.image_url, product.brand,
                      product.quantity, product.product_url)
    )
