"""Carrefour (carrefour.fr).

Protected by Cloudflare: from a datacenter IP the search page is usually
replaced by a challenge, which is reported as "blocked". Running the app on a
home connection with ``PRIXMALIN_BROWSER_HEADLESS=false`` and/or
``PRIXMALIN_BROWSER_CHANNEL=chrome`` gives the best results.
Prices are national without a selected store (drive prices may differ).
"""

from backend.scrapers.retail import BrowserRetailerScraper


class CarrefourScraper(BrowserRetailerScraper):
    key = "carrefour"
    display_name = "Carrefour"
    website = "https://www.carrefour.fr"
    color = "#12306b"
    location_sensitive = False

    base_url = "https://www.carrefour.fr"
    search_url = "https://www.carrefour.fr/s?q={query}"
    results_selector = (
        "[data-testid='product-card-container'], .product-grid-item, "
        "article[class*='product'], .ds-product-card"
    )
    api_url_keywords = ("/s?", "search", "product", "catalog")

    card_selectors = (
        "[data-testid='product-card-container']",
        ".product-grid-item",
        ".ds-product-card",
        "article[class*='product-card']",
        "[class*='ProductCard']",
        "li[class*='product']",
    )
    name_selectors = (
        "[data-testid='product-card-title']",
        ".product-card-title",
        "h2",
        "h3",
        "a[title]",
        "[class*='title']",
    )
    brand_selectors = ("[data-testid='product-card-brand']", "[class*='brand']")
    price_selectors = (
        "[data-testid='product-card-price']",
        ".product-price__amount",
        "[class*='price__amount']",
        "[class*='Price']",
        "[class*='price']",
    )
    unit_price_selectors = (
        "[data-testid='product-card-unit-price']",
        ".product-price__unit",
        "[class*='unit-price']",
        "[class*='per-unit']",
        "[class*='unitPrice']",
    )
    quantity_selectors = (
        "[data-testid='product-card-format']",
        "[class*='packaging']",
        "[class*='format']",
    )
