"""Pydantic models shared by the scrapers, the services and the API."""

from __future__ import annotations

import hashlib
import math
import re
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Unit = Literal["kg", "L", "unité"]
StoreStatus = Literal[
    "ok",  # results found
    "empty",  # the store answered but has no matching product
    "blocked",  # anti-bot protection (Cloudflare, DataDome…)
    "timeout",
    "error",
    "location_required",  # prices need a postal code / store selection
]

POSTAL_CODE_RE = re.compile(r"^\d{5}$")
MAX_PRICE = 10_000.0


def _safe_url(value: str | None) -> str | None:
    """Only keep absolute http(s) URLs: scraped data is untrusted input."""
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    if value.startswith("//"):
        value = "https:" + value
    if not re.match(r"^https?://[^\s/$.?#][^\s]*$", value, re.IGNORECASE):
        return None
    return value


def _safe_price(value: float | None) -> float | None:
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(value) or value <= 0 or value >= MAX_PRICE:
        return None
    return round(value, 2)


class ScrapedProduct(BaseModel):
    """A product offer found on a retailer website."""

    id: str = ""
    store: str
    store_name: str
    name: str = Field(min_length=1, max_length=300)
    brand: str | None = None
    price: float | None = None
    # Normalized unit price (price per kg, per litre or per unit).
    unit_price: float | None = None
    unit: Unit | None = None
    # Raw unit-price label as displayed by the retailer (fallback display).
    price_per_unit: str | None = None
    quantity: str | None = None
    original_price: float | None = None  # strike-through price when on promo
    promo_label: str | None = None
    price_note: str | None = None
    available_from: date | None = None  # offer not yet available in store
    valid_until: date | None = None
    category: str | None = None
    image_url: str | None = None
    product_url: str = ""
    in_stock: bool | None = None
    relevance: float = 1.0

    @field_validator("name", "brand", "price_per_unit", "quantity", "promo_label",
                     "price_note", "category", mode="before")
    @classmethod
    def _clean_text(cls, value):
        if value is None:
            return None
        if not isinstance(value, str):
            value = str(value)
        value = re.sub(r"\s+", " ", value).strip()
        return value or None

    @field_validator("price", "original_price", "unit_price", mode="before")
    @classmethod
    def _check_price(cls, value):
        return _safe_price(value)

    @field_validator("image_url", mode="before")
    @classmethod
    def _check_image_url(cls, value):
        return _safe_url(value)

    @field_validator("product_url", mode="before")
    @classmethod
    def _check_product_url(cls, value):
        return _safe_url(value) or ""

    @model_validator(mode="after")
    def _finalize(self) -> ScrapedProduct:
        if self.original_price is not None and (
            self.price is None or self.original_price <= self.price
        ):
            self.original_price = None
        if self.unit_price is None:
            self.unit = None
        if not self.id:
            basis = self.product_url or f"{self.name}|{self.brand or ''}|{self.quantity or ''}"
            digest = hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]
            self.id = f"{self.store}:{digest}"
        return self


class StoreResult(BaseModel):
    """Outcome of the search on one retailer."""

    store: str
    store_name: str
    status: StoreStatus
    message: str | None = None
    count: int = 0
    cached: bool = False
    duration_ms: int | None = None
    fetched_at: datetime | None = None


class SearchResponse(BaseModel):
    query: str
    postal_code: str | None = None
    results: list[ScrapedProduct]
    stores: list[StoreResult] = []
    # True when no product matched every keyword and partial matches are shown.
    approximate: bool = False
    # User-facing messages for stores that failed (kept for older clients).
    errors: list[str] = []


class LocationConfig(BaseModel):
    postal_code: str

    @field_validator("postal_code")
    @classmethod
    def _check(cls, value: str) -> str:
        value = value.strip()
        if not POSTAL_CODE_RE.match(value):
            raise ValueError("Le code postal doit contenir 5 chiffres")
        return value


class StoreConfig(BaseModel):
    store_id: str
    store_name: str


class AppConfig(BaseModel):
    postal_code: str | None = None
    stores: dict[str, StoreConfig] = {}


class StoreInfo(BaseModel):
    key: str
    name: str
    color: str
    requires_location: bool
    location_sensitive: bool
    website: str


class StoreHealth(BaseModel):
    store: str
    store_name: str
    status: Literal["ok", "degraded", "down", "unknown"]
    runs_24h: int
    success_rate_24h: float | None
    last_success_at: datetime | None
    last_status: str | None
    last_error: str | None
    # Set while the circuit breaker pauses this store after repeated failures.
    paused_until: datetime | None = None


class PricePoint(BaseModel):
    date: date
    price: float
    unit_price: float | None = None
    unit: Unit | None = None


class PriceHistory(BaseModel):
    product_id: str
    store: str
    name: str
    points: list[PricePoint]


class Commune(BaseModel):
    postal_code: str
    communes: list[str]


class BasketItemQuery(BaseModel):
    query: str = Field(min_length=1, max_length=100)
    quantity: int = Field(1, ge=1, le=99)


class BasketCompareRequest(BaseModel):
    items: list[BasketItemQuery] = Field(min_length=1, max_length=30)
    stores: list[str] | None = None
    postal_code: str | None = None

    @field_validator("postal_code")
    @classmethod
    def _check_postal_code(cls, value: str | None) -> str | None:
        if value in (None, ""):
            return None
        if not POSTAL_CODE_RE.match(value):
            raise ValueError("Le code postal doit contenir 5 chiffres")
        return value


class BasketLine(BaseModel):
    query: str
    quantity: int
    product: ScrapedProduct | None = None
    line_total: float | None = None


class BasketStoreTotal(BaseModel):
    store: str
    store_name: str
    total: float | None
    found: int
    missing: list[str]
    lines: list[BasketLine]
    status: StoreStatus
    message: str | None = None


class BasketCompareResponse(BaseModel):
    items: int
    stores: list[BasketStoreTotal]
    cheapest_store: str | None = None
