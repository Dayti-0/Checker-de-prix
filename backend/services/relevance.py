"""Query/product matching and ranking.

Retailer search engines return many loosely related products ("farine" also
returns sugar and yeast). Each product gets a relevance score:

* ``1.0`` — the product *is* the searched item: every keyword is present and
  the name's head noun is one of them ("Huile de tournesol 1 L");
* ``0.9`` — every keyword is present but the product is something else made
  with it ("Sardines à l'huile de tournesol");
* ``< 0.8`` — only some keywords are present (partial match).

Matching works on whole words, accents and case ignored, with a light French
plural stemming ("tomates" = "tomate", "eaux" = "eau"), so "eau" does not
match "gâteau". A keyword of 4+ letters also matches the beginning of a word
("choco" → "chocolat").
"""

from __future__ import annotations

import re
import unicodedata

from backend.models import ScrapedProduct

STOP_WORDS = frozenset({
    "de", "du", "des", "d", "le", "la", "les", "l", "un", "une", "au", "aux", "et", "ou",
    "en", "a", "pour", "avec", "sans", "sur", "par",
})
# Packaging words that come before the actual product name.
CONTAINER_WORDS = frozenset({
    "tablette", "paquet", "sachet", "bouteille", "pack", "lot", "boite", "pot", "brique",
    "barquette", "filet", "bocal", "flacon", "bidon", "coffret", "etui", "carton", "bac",
    "baril", "canette", "recharge", "maxi", "mini", "format", "family", "familial",
})

EXACT = 0.9  # threshold for "every keyword present"

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalize(text: str) -> str:
    """Lowercase and strip accents."""
    nfkd = unicodedata.normalize("NFKD", text.lower().replace("œ", "oe"))
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def tokenize(text: str) -> list[str]:
    return [t for t in _NON_ALNUM.split(normalize(text)) if t]


def stem(token: str) -> str:
    if len(token) > 4 and token.endswith("aux") and not token.endswith("eaux"):
        return token[:-3] + "al"  # animaux → animal
    if len(token) > 3 and token[-1] in "sx":
        return token[:-1]
    return token


def keywords(query: str) -> list[str]:
    return [stem(t) for t in tokenize(query) if t not in STOP_WORDS and len(t) > 1]


def normalize_query(query: str) -> str:
    """Canonical form of a query, used for cache keys."""
    return " ".join(tokenize(query))


def _matches(keyword: str, word: str) -> bool:
    return keyword == word or (len(keyword) >= 4 and word.startswith(keyword))


def _head_word(product: ScrapedProduct) -> str | None:
    """First meaningful word of the product name (skips packaging and brand)."""
    brand_words = {stem(t) for t in tokenize(product.brand or "")}
    for token in tokenize(product.name):
        if token in STOP_WORDS or token.isdigit() or len(token) < 2:
            continue
        word = stem(token)
        if word in CONTAINER_WORDS or token in CONTAINER_WORDS or word in brand_words:
            continue
        return word
    return None


def score(product: ScrapedProduct, query: str) -> float:
    query_keywords = keywords(query)
    haystack = f"{product.name} {product.brand or ''}"
    if not query_keywords:
        # Queries made of single letters / stop words only ("M&M's").
        compact_query = "".join(tokenize(query))
        if not compact_query:
            return 1.0
        return 1.0 if compact_query in "".join(tokenize(haystack)) else 0.0
    words = {stem(t) for t in tokenize(haystack)}
    matched = sum(1 for k in query_keywords if any(_matches(k, w) for w in words))
    coverage = matched / len(query_keywords)
    if coverage < 1:
        return round(0.8 * coverage, 3)
    head = _head_word(product)
    if head is None or any(_matches(k, head) for k in query_keywords):
        return 1.0
    return EXACT


def filter_relevant(products: list[ScrapedProduct], query: str) -> tuple[list[ScrapedProduct], bool]:
    """Keep products containing every keyword; fall back to partial matches.

    Returns (products, approximate): ``approximate`` is True when no product
    contains every keyword and partial matches (≥ half the keywords) are kept.
    """
    for product in products:
        product.relevance = score(product, query)
    exact = [p for p in products if p.relevance >= EXACT]
    if exact:
        return exact, False
    partial = [p for p in products if p.relevance >= 0.4]
    return partial, bool(partial)
