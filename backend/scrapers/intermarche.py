"""Intermarché (intermarche.com).

Prices depend on the selected store ("point de vente"), so a postal code is
required. Protected by DataDome: automated sessions are frequently
challenged, which is reported as "blocked".
"""

from backend.scrapers.retail import BrowserRetailerScraper


class IntermarcheScraper(BrowserRetailerScraper):
    key = "intermarche"
    display_name = "Intermarché"
    website = "https://www.intermarche.com"
    color = "#f2b400"
    requires_location = True
    location_sensitive = True

    base_url = "https://www.intermarche.com"
    search_url = "https://www.intermarche.com/recherche/{query}"
    query_in_path = True
    results_selector = "[data-testid*='product'], [class*='productCard'], article"
    api_url_keywords = ("search", "recherche", "product", "produit", "article")

    card_selectors = (
        "[data-testid='product-card']",
        "[class*='productCard']",
        "[class*='ProductCard']",
        "[class*='product-card']",
        "article",
    )
    name_selectors = (
        "[data-testid='product-card-title']",
        "[class*='productCard__title']",
        "[class*='title']",
        "h2",
        "h3",
        "a[title]",
    )
    brand_selectors = ("[class*='brand']", "[class*='Brand']")
    price_selectors = (
        "[data-testid='product-card-price']",
        "[class*='productCard__price']",
        "[class*='price']",
        "[class*='Price']",
    )
    unit_price_selectors = (
        "[class*='unitPrice']",
        "[class*='unit-price']",
        "[class*='pricePer']",
        "[class*='price-per']",
    )
    quantity_selectors = ("[class*='packaging']", "[class*='conditionnement']", "[class*='format']")

    store_button_selectors = (
        "[data-testid='store-selector']",
        ".pdv-selector",
        ".header-pdv",
        "button:has-text('Choisir mon magasin')",
        "button:has-text('Choisir un magasin')",
        "[class*='StoreSelector']",
    )
    store_input_selectors = (
        "input[placeholder*='postal' i]",
        "input[placeholder*='ville' i]",
        "input[name*='postal' i]",
        "input[name*='search' i]",
    )
    store_result_selectors = (
        "button:has-text('Choisir ce magasin')",
        "button:has-text('Choisir')",
        ".pdv-item button",
        "[class*='store-list'] button",
        "[class*='storeList'] button",
    )
