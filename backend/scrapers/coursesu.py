"""Courses U — Super U / Hyper U / U Express (coursesu.com).

Prices are only displayed once a store is selected, so a postal code is
required. The selected store is kept in a per-postal-code browser profile
(cookies) under ``data/browser_state``. Protected by Cloudflare.
"""

from backend.scrapers.retail import BrowserRetailerScraper


class CoursesUScraper(BrowserRetailerScraper):
    key = "coursesu"
    display_name = "Courses U"
    website = "https://www.coursesu.com"
    color = "#e2001a"
    requires_location = True
    location_sensitive = True

    base_url = "https://www.coursesu.com"
    search_url = "https://www.coursesu.com/recherche?q={query}"
    results_selector = ".product-tile, [data-pid], [class*='product-tile'], article"
    api_url_keywords = ("search", "recherche", "product", "produit", "Search-")

    card_selectors = (
        ".product-tile",
        "[data-pid]",
        "[class*='product-tile']",
        "[class*='productCard']",
        "[class*='product-card']",
        "article",
    )
    name_selectors = (
        ".product-tile-name",
        ".pdp-link a",
        "[class*='product-name']",
        "[class*='title']",
        "h2",
        "h3",
        "a[title]",
    )
    brand_selectors = (".product-brand", "[class*='brand']")
    price_selectors = (
        ".sales .value",
        "[itemprop='price']",
        "[class*='price-sales']",
        "[class*='price']",
        "[class*='Price']",
    )
    unit_price_selectors = (
        "[class*='unit-price']",
        "[class*='price-per']",
        "[class*='pricePer']",
        "[class*='unitPrice']",
    )
    quantity_selectors = ("[class*='packaging']", "[class*='quantity']", "[class*='format']")

    store_button_selectors = (
        "[data-testid='store-selector']",
        ".store-selector",
        ".header-store",
        "button:has-text('Choisir mon magasin')",
        "button:has-text('Choisir un magasin')",
        "[class*='store-selector']",
    )
    store_input_selectors = (
        "input[placeholder*='postal' i]",
        "input[placeholder*='ville' i]",
        "input[name*='postal' i]",
        "input[name*='address' i]",
        ".store-search input",
    )
    store_result_selectors = (
        "button:has-text('Choisir ce magasin')",
        "button:has-text('Sélectionner')",
        ".store-list .store-item button",
        "[class*='store-list'] button",
        "[class*='storeList'] button",
    )
