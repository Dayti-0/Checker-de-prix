"""PrixMalin web application (API + frontend).

Run with ``python -m backend.main`` (settings: see ``backend/config.py``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from http import HTTPStatus

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.api import router as api_router
from backend.config import (
    APP_NAME,
    APP_VERSION,
    DEFAULT_DATA_DIR,
    FRONTEND_DIR,
    Settings,
    get_settings,
)
from backend.database import LEGACY_DB_PATH, Database, adopt_legacy_database, set_db
from backend.errors import HTTP_ERRORS, validation_detail
from backend.logging_config import setup_logging
from backend.scrapers.registry import ScraperRegistry
from backend.security import RateLimitMiddleware, RequestLogMiddleware, SecurityHeadersMiddleware
from backend.services.search import SearchService

logger = logging.getLogger("prixmalin")

PURGE_INTERVAL_SECONDS = 3600


async def _purge_periodically(db: Database) -> None:
    while True:
        await asyncio.sleep(PURGE_INTERVAL_SECONDS)
        try:
            deleted = await db.purge_expired()
            if deleted:
                logger.info("Purged %d expired cache entries", deleted)
        except Exception:
            logger.exception("Cache purge failed")


def create_app(settings: Settings | None = None, registry: ScraperRegistry | None = None) -> FastAPI:
    settings = settings or get_settings()
    setup_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.db_path is None and settings.data_dir.resolve() == DEFAULT_DATA_DIR.resolve():
            adopt_legacy_database(settings.database_path, LEGACY_DB_PATH)
        db = Database(settings.database_path)
        await db.connect()
        set_db(db)
        await db.purge_expired()
        app.state.db = db
        app.state.registry = registry or ScraperRegistry.build(settings, db)
        app.state.search_service = SearchService(app.state.registry, db, settings)
        purge_task = asyncio.create_task(_purge_periodically(db))
        logger.info("%s %s started (%s)", APP_NAME, APP_VERSION, settings.env)
        try:
            yield
        finally:
            purge_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await purge_task
            await app.state.registry.aclose()
            await db.close()
            set_db(None)

    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        description="Comparateur de prix des supermarchés français.",
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.settings = settings

    # Middlewares (the last added runs first).
    app.add_middleware(
        RateLimitMiddleware,
        limit_per_minute=settings.rate_limit_per_minute,
        paths=("/api/search", "/api/basket", "/api/geo"),
        trust_proxy_headers=settings.trust_proxy_headers,
    )
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.is_production)
    app.add_middleware(RequestLogMiddleware)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        if detail == HTTPStatus(exc.status_code).phrase:  # Starlette's default English text
            detail = HTTP_ERRORS.get(exc.status_code, detail)
        return JSONResponse({"detail": detail}, status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": validation_detail(exc.errors())}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error on %s", request.url.path)
        return JSONResponse({"detail": HTTP_ERRORS[500]}, status_code=500)

    app.include_router(api_router)
    _mount_frontend(app)
    return app


def _mount_frontend(app: FastAPI) -> None:
    index_html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    index_html = index_html.replace("{{VERSION}}", APP_VERSION)
    no_cache = {"Cache-Control": "no-cache"}

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def index() -> HTMLResponse:
        return HTMLResponse(index_html, headers=no_cache)

    @app.api_route("/sw.js", methods=["GET", "HEAD"], include_in_schema=False)
    async def service_worker() -> Response:
        # Served from the root so that it can control the whole application.
        content = (FRONTEND_DIR / "sw.js").read_text(encoding="utf-8")
        return Response(content.replace("{{VERSION}}", APP_VERSION),
                        media_type="text/javascript", headers=no_cache)

    @app.api_route("/manifest.webmanifest", methods=["GET", "HEAD"], include_in_schema=False)
    async def manifest() -> FileResponse:
        return FileResponse(FRONTEND_DIR / "manifest.webmanifest",
                            media_type="application/manifest+json")

    @app.api_route("/favicon.ico", methods=["GET", "HEAD"], include_in_schema=False)
    async def favicon() -> FileResponse:
        return FileResponse(FRONTEND_DIR / "icons" / "favicon.ico", media_type="image/x-icon")

    app.mount("/static", CachedStaticFiles(directory=str(FRONTEND_DIR)), name="static")


class CachedStaticFiles(StaticFiles):
    """Static files with a cache policy suited to each kind of asset.

    Code (JS modules, CSS) is revalidated on every load (cheap 304 thanks to
    ETag) so that an update is never mixed with stale modules; pictures can be
    kept for a week.
    """

    REVALIDATE = (".js", ".css", ".html", ".webmanifest")

    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = (
                "no-cache" if path.endswith(self.REVALIDATE) else "public, max-age=604800"
            )
        return response


app = create_app()


def run() -> None:
    settings = get_settings()
    uvicorn.run(
        "backend.main:app" if settings.reload else app,
        host=settings.host,
        port=settings.port,
        reload=settings.reload,
        proxy_headers=settings.trust_proxy_headers,
        # The reverse proxy is the only client when its headers are trusted.
        forwarded_allow_ips="*" if settings.trust_proxy_headers else None,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    run()
