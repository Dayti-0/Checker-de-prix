"""HTTP hardening: security headers, request logging and rate limiting."""

from __future__ import annotations

import logging
import time
import uuid
from collections import deque

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

logger = logging.getLogger("prixmalin.http")

CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    # Product pictures come from the retailers' CDNs.
    "img-src 'self' https: data:",
    "connect-src 'self'",
    "font-src 'self'",
    "manifest-src 'self'",
    "worker-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])
# Swagger UI (/api/docs) loads its assets from a CDN and uses inline scripts.
DOCS_CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
    "img-src 'self' https: data:",
    "frame-ancestors 'none'",
])


def client_ip(request: Request, trust_proxy_headers: bool) -> str:
    if trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, hsts: bool = False):
        super().__init__(app)
        self._hsts = hsts

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        headers = response.headers
        policy = (
            DOCS_CONTENT_SECURITY_POLICY
            if request.url.path.startswith("/api/docs")
            else CONTENT_SECURITY_POLICY
        )
        headers.setdefault("Content-Security-Policy", policy)
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        headers.setdefault("Permissions-Policy", "geolocation=(self), camera=(), microphone=()")
        headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if self._hsts and request.url.scheme == "https":
            headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response


class RequestLogMiddleware(BaseHTTPMiddleware):
    """Logs API calls with their duration and a request id."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("%s %s failed [%s]", request.method, request.url.path, request_id)
            raise
        duration_ms = (time.perf_counter() - start) * 1000
        response.headers["X-Request-ID"] = request_id
        if request.url.path.startswith("/api/"):
            logger.info("%s %s -> %d (%.0f ms) [%s]", request.method, request.url.path,
                        response.status_code, duration_ms, request_id)
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Sliding-window limit per client IP on the expensive endpoints.

    In-memory: fine for a single server process. Use a shared store (Redis)
    when running several instances.
    """

    def __init__(self, app, *, limit_per_minute: int, paths: tuple[str, ...],
                 trust_proxy_headers: bool = False):
        super().__init__(app)
        self._limit = limit_per_minute
        self._paths = paths
        self._trust_proxy = trust_proxy_headers
        self._hits: dict[str, deque[float]] = {}
        self._last_cleanup = time.monotonic()

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if self._limit <= 0 or not request.url.path.startswith(self._paths):
            return await call_next(request)
        now = time.monotonic()
        key = client_ip(request, self._trust_proxy)
        window = self._hits.setdefault(key, deque())
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= self._limit:
            retry_after = max(1, int(60 - (now - window[0])) + 1)
            return JSONResponse(
                {"detail": "Trop de recherches, patientez quelques secondes."},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
        window.append(now)
        if now - self._last_cleanup > 300:
            self._cleanup(now)
        return await call_next(request)

    def _cleanup(self, now: float) -> None:
        self._last_cleanup = now
        for key in [k for k, w in self._hits.items() if not w or now - w[-1] > 60]:
            del self._hits[key]
