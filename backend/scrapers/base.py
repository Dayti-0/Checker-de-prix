"""Scraper interface and error types."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar

from backend.models import ScrapedProduct


@dataclass(frozen=True)
class SearchContext:
    """Per-request parameters that influence what a retailer returns."""

    postal_code: str | None = None


class ScraperError(Exception):
    """A scraper could not complete a search.

    ``user_message`` is safe to show to end users (French); the exception
    message itself is technical and only logged.
    """

    status = "error"
    retryable = True
    default_user_message = "Service momentanément indisponible, réessayez plus tard."

    def __init__(self, message: str = "", *, user_message: str | None = None):
        super().__init__(message or self.default_user_message)
        self.user_message = user_message or self.default_user_message


class ScraperBlockedError(ScraperError):
    """The retailer served an anti-bot challenge (Cloudflare, DataDome…)."""

    status = "blocked"
    retryable = False
    default_user_message = (
        "Le site bloque temporairement les recherches automatiques "
        "(protection anti-robot). Réessayez plus tard."
    )


class LocationRequiredError(ScraperError):
    """Prices can only be displayed once a store / postal code is selected."""

    status = "location_required"
    retryable = False
    default_user_message = "Indiquez votre code postal pour voir les prix de cette enseigne."


class ScraperUnavailableError(ScraperError):
    """The scraper cannot run in this environment (e.g. browser not installed)."""

    retryable = False
    default_user_message = "Cette enseigne est indisponible sur ce serveur."


class BaseScraper(ABC):
    key: ClassVar[str]
    display_name: ClassVar[str]
    website: ClassVar[str]
    color: ClassVar[str] = "#2563eb"
    # Prices cannot be shown at all without a selected store.
    requires_location: ClassVar[bool] = False
    # Prices may change with the selected store (cache per location).
    location_sensitive: ClassVar[bool] = False

    @property
    def store_name(self) -> str:  # backward compatible alias
        return self.display_name

    @abstractmethod
    async def search(self, query: str, context: SearchContext | None = None) -> list[ScrapedProduct]:
        """Search the retailer and return the products found (unfiltered)."""

    async def setup_location(self, postal_code: str) -> bool:
        """Select the store nearest to ``postal_code``. Returns True on success."""
        return True

    async def aclose(self) -> None:
        """Release resources (HTTP clients…)."""
