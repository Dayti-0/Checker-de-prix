"""Default location (postal code) and postal-code lookups.

The postal code is primarily kept by each client (browser localStorage) and
sent with every search, so several users can use the same server. The value
saved here is only a server-wide default used when a request carries none.
"""

from __future__ import annotations

import logging
import time

import httpx

from backend.config import get_settings
from backend.database import get_db
from backend.models import AppConfig, StoreConfig

logger = logging.getLogger(__name__)

CONFIG_KEY = "app_config"
GEOCODER_URL = "https://data.geopf.fr/geocodage"
_COMMUNE_CACHE_TTL = 24 * 3600
_commune_cache: dict[str, tuple[float, list[str]]] = {}


async def get_app_config() -> AppConfig:
    raw = await get_db().get_config(CONFIG_KEY)
    if raw:
        try:
            return AppConfig.model_validate_json(raw)
        except ValueError:
            logger.warning("Invalid app config in database, ignoring it")
    return AppConfig(postal_code=get_settings().default_postal_code)


async def save_app_config(config: AppConfig) -> None:
    await get_db().set_config(CONFIG_KEY, config.model_dump_json())


async def set_postal_code(postal_code: str) -> AppConfig:
    config = await get_app_config()
    config.postal_code = postal_code
    await save_app_config(config)
    return config


async def set_store_config(store_key: str, store_id: str, store_name: str) -> AppConfig:
    config = await get_app_config()
    config.stores[store_key] = StoreConfig(store_id=store_id, store_name=store_name)
    await save_app_config(config)
    return config


async def get_default_postal_code() -> str | None:
    return (await get_app_config()).postal_code


async def lookup_communes(postal_code: str) -> list[str]:
    """Return the names of the communes served by a postal code.

    Uses the French national geocoder (IGN Géoplateforme, open data). Best
    effort: returns an empty list when the service is unreachable.
    """
    cached = _commune_cache.get(postal_code)
    if cached and time.time() - cached[0] < _COMMUNE_CACHE_TTL:
        return cached[1]
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.get(
                f"{GEOCODER_URL}/search",
                params={"q": postal_code, "type": "municipality", "limit": 20},
            )
            resp.raise_for_status()
            features = resp.json().get("features", [])
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("Postal code lookup failed for %s: %s", postal_code, exc)
        return []
    names: list[str] = []
    for feature in features:
        props = feature.get("properties") or {}
        if props.get("postcode") == postal_code:
            name = props.get("city") or props.get("name")
            if name and name not in names:
                names.append(name)
    _commune_cache[postal_code] = (time.time(), names)
    return names


async def reverse_geocode(lat: float, lon: float) -> tuple[str, str] | None:
    """Return (postal_code, city) for coordinates, or None."""
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.get(
                f"{GEOCODER_URL}/reverse",
                params={"lat": lat, "lon": lon, "index": "address", "limit": 1},
            )
            resp.raise_for_status()
            features = resp.json().get("features", [])
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("Reverse geocoding failed: %s", exc)
        return None
    if not features:
        return None
    props = features[0].get("properties") or {}
    postcode, city = props.get("postcode"), props.get("city")
    if not postcode:
        return None
    return postcode, city or ""
