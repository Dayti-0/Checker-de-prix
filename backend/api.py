"""HTTP API (JSON). Interactive documentation: /api/docs."""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request
from fastapi.responses import StreamingResponse

from backend.config import APP_VERSION
from backend.models import (
    POSTAL_CODE_RE,
    AppConfig,
    BasketCompareRequest,
    BasketCompareResponse,
    Commune,
    LocationConfig,
    PriceHistory,
    PricePoint,
    SearchResponse,
    StoreHealth,
    StoreInfo,
)
from backend.services import location as location_service
from backend.services.monitoring import store_health
from backend.services.search import SearchService, clean_query

router = APIRouter(prefix="/api")

QueryParam = Annotated[str, Query(min_length=1, max_length=100, description="Produit recherché")]
StoresParam = Annotated[
    str | None, Query(max_length=200, description="Enseignes séparées par des virgules")
]
PostalCodeParam = Annotated[
    str | None, Query(pattern=r"^\d{5}$", description="Code postal (5 chiffres)")
]
RefreshParam = Annotated[
    bool, Query(description="Ignorer le cache et interroger les sites (rafraîchissement manuel)")
]


def _service(request: Request) -> SearchService:
    return request.app.state.search_service


def _parse_stores(service: SearchService, stores: str | None) -> list[str] | None:
    if not stores:
        return None
    keys = [s.strip().lower() for s in stores.split(",") if s.strip()]
    if not service.resolve_scrapers(keys):
        raise HTTPException(status_code=400, detail="Aucune enseigne valide sélectionnée.")
    return keys


def _clean(q: str) -> str:
    query = clean_query(q)
    if not query:
        raise HTTPException(status_code=422, detail="Recherche vide.")
    return query


async def _postal_code(postal_code: str | None) -> str | None:
    return postal_code or await location_service.get_default_postal_code()


def require_admin(
    request: Request,
    authorization: Annotated[str | None, Header(include_in_schema=False)] = None,
) -> None:
    """Guard for endpoints that change server-wide settings."""
    settings = request.app.state.settings
    token = settings.admin_token.get_secret_value() if settings.admin_token else None
    if token:
        expected = f"Bearer {token}".encode()
        if not authorization or not secrets.compare_digest(authorization.encode(), expected):
            raise HTTPException(status_code=401, detail="Authentification requise.",
                                headers={"WWW-Authenticate": "Bearer"})
    elif settings.is_production:
        raise HTTPException(status_code=403,
                            detail="Modification désactivée sur ce serveur (PRIXMALIN_ADMIN_TOKEN non défini).")


# --- Health & metadata ------------------------------------------------------------


@router.get("/health", summary="Liveness probe")
async def health(request: Request) -> dict:
    return {
        "status": "ok",
        "version": APP_VERSION,
        "stores": list(request.app.state.registry.scrapers),
    }


@router.get("/stores", response_model=list[StoreInfo], summary="Enseignes disponibles")
async def stores(request: Request) -> list[StoreInfo]:
    return [
        StoreInfo(
            key=s.key,
            name=s.display_name,
            color=s.color,
            requires_location=s.requires_location,
            location_sensitive=s.location_sensitive,
            website=s.website,
        )
        for s in request.app.state.registry.scrapers.values()
    ]


@router.get("/status", summary="Santé des scrapers (24 h)")
async def status(request: Request) -> dict[str, list[StoreHealth]]:
    db = request.app.state.db
    service = _service(request)
    healths = []
    for scraper in request.app.state.registry.scrapers.values():
        health_info = await store_health(db, scraper)
        is_open, open_until = service.breaker_state(scraper.key)
        if is_open:
            health_info.paused_until = datetime.fromtimestamp(open_until, tz=UTC)
        healths.append(health_info)
    return {"stores": healths}


# --- Search -------------------------------------------------------------------------


@router.get("/search", response_model=SearchResponse, summary="Recherche multi-enseignes")
async def search(
    request: Request,
    q: QueryParam,
    stores: StoresParam = None,
    postal_code: PostalCodeParam = None,
    refresh: RefreshParam = False,
) -> SearchResponse:
    service = _service(request)
    return await service.search(
        _clean(q), _parse_stores(service, stores), await _postal_code(postal_code), refresh
    )


@router.get(
    "/search/stream",
    summary="Recherche multi-enseignes en flux (NDJSON)",
    description=(
        "Une ligne JSON par événement : `start`, puis un `store` par enseigne dès "
        "qu'elle répond, puis `done`."
    ),
)
async def search_stream(
    request: Request,
    q: QueryParam,
    stores: StoresParam = None,
    postal_code: PostalCodeParam = None,
    refresh: RefreshParam = False,
) -> StreamingResponse:
    service = _service(request)
    query = _clean(q)
    store_keys = _parse_stores(service, stores)
    postal = await _postal_code(postal_code)
    scrapers = service.resolve_scrapers(store_keys)

    async def events() -> AsyncIterator[bytes]:
        started = time.monotonic()
        yield _ndjson({
            "type": "start",
            "query": query,
            "postal_code": postal,
            "stores": [{"store": s.key, "store_name": s.display_name} for s in scrapers],
        })
        async for outcome in service.stream(query, store_keys, postal, refresh):
            if await request.is_disconnected():
                break
            yield _ndjson({
                "type": "store",
                "store": outcome.to_result().model_dump(mode="json"),
                "results": [p.model_dump(mode="json") for p in outcome.products],
                "approximate": outcome.approximate,
            })
        yield _ndjson({"type": "done", "duration_ms": int((time.monotonic() - started) * 1000)})

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def _ndjson(payload: dict) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


@router.post("/basket/compare", response_model=BasketCompareResponse,
             summary="Coût estimé d'une liste de courses par enseigne")
async def basket_compare(request: Request, body: BasketCompareRequest) -> BasketCompareResponse:
    service = _service(request)
    stores_param = ",".join(body.stores) if body.stores else None
    return await service.compare_basket(
        body.items,
        _parse_stores(service, stores_param),
        await _postal_code(body.postal_code),
    )


# --- Price history --------------------------------------------------------------------


@router.get("/products/{product_id:path}/history", response_model=PriceHistory,
            summary="Historique de prix d'un produit")
async def product_history(
    request: Request,
    product_id: Annotated[str, Path(min_length=3, max_length=200)],
    postal_code: PostalCodeParam = None,
) -> PriceHistory:
    store = product_id.split(":", 1)[0]
    scraper = request.app.state.registry.get(store)
    location = postal_code if scraper is not None and scraper.location_sensitive else ""
    rows = await request.app.state.db.get_price_history(product_id, location or "")
    if not rows:
        raise HTTPException(status_code=404, detail="Aucun historique pour ce produit.")
    return PriceHistory(
        product_id=product_id,
        store=rows[-1]["store"],
        name=rows[-1]["name"],
        points=[
            PricePoint(date=row["observed_day"], price=row["price"],
                       unit_price=row["unit_price"], unit=row["unit"])
            for row in rows
        ],
    )


# --- Location -----------------------------------------------------------------------------


@router.get("/geo/communes", response_model=Commune, summary="Communes d'un code postal")
async def communes(postal_code: Annotated[str, Query(pattern=r"^\d{5}$")]) -> Commune:
    return Commune(postal_code=postal_code,
                   communes=await location_service.lookup_communes(postal_code))


@router.get("/geo/reverse", summary="Code postal à partir de coordonnées GPS")
async def reverse(
    lat: Annotated[float, Query(ge=41.0, le=51.5)],
    lon: Annotated[float, Query(ge=-5.5, le=10.0)],
) -> dict:
    found = await location_service.reverse_geocode(round(lat, 4), round(lon, 4))
    if not found or not POSTAL_CODE_RE.match(found[0]):
        raise HTTPException(status_code=404, detail="Code postal introuvable pour cette position.")
    return {"postal_code": found[0], "city": found[1]}


@router.post("/config/location", response_model=AppConfig,
             summary="Code postal par défaut du serveur (administrateur)",
             dependencies=[Depends(require_admin)])
async def set_location(body: LocationConfig) -> AppConfig:
    return await location_service.set_postal_code(body.postal_code)


@router.get("/config/stores", response_model=AppConfig, summary="Configuration enregistrée")
async def get_config() -> AppConfig:
    return await location_service.get_app_config()
