"""Shared, bounded pool of Playwright browsers.

Why a pool of worker threads?

* Playwright's *sync* API is used from dedicated threads: the async API needs
  subprocess support from the asyncio event loop, which is missing on Windows
  with some loop policies (see git history).
* Each worker keeps one Chromium instance alive and gives every job a fresh,
  isolated browser context. Launching a browser per search (the previous
  design) cost 1-3 s and ~300 MB per store and per request, without limit.
* The pool size caps memory and CPU use, whatever the number of users.
* Browsers are closed after a period of inactivity to free memory.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import queue
import re
import sys
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlparse

from backend.config import Settings
from backend.scrapers.base import ScraperBlockedError, ScraperUnavailableError

logger = logging.getLogger(__name__)

T = TypeVar("T")

_STOP = object()

_CHALLENGE_TITLES = (
    "just a moment",
    "un instant",
    "attention required",
    "access denied",
    "accès refusé",
    "acces refuse",
    "pardon our interruption",
    "please verify",
    "vérification de sécurité",
)
_CHALLENGE_MARKERS = (
    "captcha-delivery.com",  # DataDome
    "/cdn-cgi/challenge-platform/",  # Cloudflare
    "cf-chl-",
    "_cf_chl_opt",
    "px-captcha",  # PerimeterX / HUMAN
    "geo.captcha-delivery",
)

_COOKIE_BUTTONS = (
    "#onetrust-accept-btn-handler",
    "#didomi-notice-agree-button",
    "#footer_tc_privacy_button_2",
    "#CybsAcceptAll",
    "[data-testid='uc-accept-all-button']",
    "[data-testid='accept-cookies']",
    "button:has-text('Tout accepter')",
    "button:has-text('Accepter et fermer')",
    "button:has-text('Accepter')",
    "button:has-text(\"J'accepte\")",
)


@dataclass
class PageCapture:
    """What a browser job brings back: enough to parse products offline."""

    url: str
    status: int | None
    title: str
    html: str
    json_payloads: list[tuple[str, Any]] = field(default_factory=list)


@dataclass
class _Job:
    fn: Callable[[Any], Any]
    future: concurrent.futures.Future
    storage_state: Path | None
    save_state: bool
    deadline: float


def _proxy_config() -> dict | None:
    """Playwright proxy settings from the standard environment variables."""
    proxy_url = (
        os.environ.get("HTTPS_PROXY")
        or os.environ.get("https_proxy")
        or os.environ.get("HTTP_PROXY")
        or os.environ.get("http_proxy")
    )
    if not proxy_url:
        return None
    parsed = urlparse(proxy_url)
    if not parsed.hostname:
        return None
    server = f"{parsed.scheme or 'http'}://{parsed.hostname}"
    if parsed.port:
        server += f":{parsed.port}"
    config: dict = {"server": server}
    if parsed.username:
        config["username"] = parsed.username
    if parsed.password:
        config["password"] = parsed.password
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy")
    if no_proxy:
        config["bypass"] = no_proxy
    return config


def _user_agent(browser_version: str) -> str:
    major = browser_version.split(".")[0] or "131"
    if sys.platform == "darwin":
        system = "Macintosh; Intel Mac OS X 10_15_7"
    elif sys.platform.startswith("linux"):
        system = "X11; Linux x86_64"
    else:
        system = "Windows NT 10.0; Win64; x64"
    return (
        f"Mozilla/5.0 ({system}) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{major}.0.0.0 Safari/537.36"
    )


def _navigator_platform() -> str:
    if sys.platform == "darwin":
        return "MacIntel"
    if sys.platform.startswith("linux"):
        return "Linux x86_64"
    return "Win32"


class _WorkerState:
    """Playwright objects owned by one worker thread (never shared)."""

    def __init__(self) -> None:
        self.manager: Any = None
        self.playwright: Any = None
        self.browser: Any = None
        self.user_agent: str | None = None

    def ensure_browser(self, launch_options: dict) -> Any:
        if self.browser is not None and self.browser.is_connected():
            return self.browser
        self.close_browser()
        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import sync_playwright
            from playwright_stealth import Stealth
        except ImportError as exc:  # pragma: no cover - dependency missing
            raise ScraperUnavailableError(str(exc)) from exc

        if self.playwright is None:
            stealth = Stealth(
                navigator_languages_override=("fr-FR", "fr"),
                navigator_platform_override=_navigator_platform(),
            )
            self.manager = stealth.use_sync(sync_playwright())
            self.playwright = self.manager.__enter__()
        try:
            self.browser = self.playwright.chromium.launch(**launch_options)
        except PlaywrightError as exc:
            message = str(exc)
            if "Executable doesn't exist" in message or "playwright install" in message:
                raise ScraperUnavailableError(
                    message,
                    user_message=(
                        "Navigateur non installé sur le serveur : "
                        "lancez « playwright install chromium »."
                    ),
                ) from exc
            raise
        self.user_agent = _user_agent(self.browser.version)
        logger.info("Browser started (%s) in %s", self.browser.version,
                    threading.current_thread().name)
        return self.browser

    def close_browser(self) -> None:
        if self.browser is not None:
            with suppress(Exception):
                self.browser.close()
            self.browser = None
            logger.info("Browser closed in %s", threading.current_thread().name)

    def shutdown(self) -> None:
        self.close_browser()
        if self.manager is not None:
            with suppress(Exception):
                self.manager.__exit__(None, None, None)
        self.manager = self.playwright = None


class BrowserPool:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._jobs: queue.Queue = queue.Queue()
        self._workers: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._closed = False

    @property
    def size(self) -> int:
        return self._settings.browser_pool_size

    async def run(
        self,
        fn: Callable[[Any], T],
        *,
        timeout: float,
        storage_state: Path | None = None,
        save_storage_state: bool = False,
    ) -> T:
        """Run ``fn(page)`` on a pooled browser and return its result."""
        if self._closed:
            raise ScraperUnavailableError("browser pool is closed")
        self._ensure_workers()
        future: concurrent.futures.Future = concurrent.futures.Future()
        self._jobs.put(
            _Job(
                fn=fn,
                future=future,
                storage_state=storage_state,
                save_state=save_storage_state,
                deadline=time.monotonic() + timeout,
            )
        )
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            future.cancel()  # skipped if still queued; ignored if running
            raise

    def close(self) -> None:
        """Stop the workers and close their browsers (blocking, bounded)."""
        self._closed = True
        with self._lock:
            workers = list(self._workers)
        for _ in workers:
            self._jobs.put(_STOP)
        for worker in workers:
            worker.join(timeout=10)

    # --- internals (worker threads) -----------------------------------------

    def _ensure_workers(self) -> None:
        with self._lock:
            self._workers = [w for w in self._workers if w.is_alive()]
            while len(self._workers) < self.size:
                worker = threading.Thread(
                    target=self._worker_main,
                    name=f"browser-{len(self._workers) + 1}",
                    daemon=True,
                )
                worker.start()
                self._workers.append(worker)

    def _worker_main(self) -> None:
        state = _WorkerState()
        try:
            while True:
                try:
                    job = self._jobs.get(timeout=self._settings.browser_idle_timeout_seconds)
                except queue.Empty:
                    state.close_browser()
                    continue
                if job is _STOP:
                    break
                if not job.future.set_running_or_notify_cancel():
                    continue
                if time.monotonic() >= job.deadline:
                    job.future.set_exception(TimeoutError("job expired in queue"))
                    continue
                try:
                    result = self._execute(state, job)
                except BaseException as exc:  # noqa: BLE001 - forwarded to the caller
                    job.future.set_exception(exc)
                    if "Target page, context or browser has been closed" in str(exc):
                        state.close_browser()
                else:
                    job.future.set_result(result)
        finally:
            state.shutdown()

    def _launch_options(self) -> dict:
        settings = self._settings
        args = ["--disable-blink-features=AutomationControlled", "--lang=fr-FR"]
        if sys.platform.startswith("linux"):
            args.append("--disable-dev-shm-usage")
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                args.append("--no-sandbox")  # required when running as root (Docker)
        options: dict = {"headless": settings.browser_headless, "args": args}
        if settings.browser_executable_path:
            options["executable_path"] = settings.browser_executable_path
        elif settings.browser_channel:
            options["channel"] = settings.browser_channel
        elif settings.browser_headless:
            # Full Chromium in "new headless" mode: closer to a real browser
            # than the stripped-down headless shell.
            options["channel"] = "chromium"
        proxy = _proxy_config()
        if proxy:
            options["proxy"] = proxy
        return options

    def _execute(self, state: _WorkerState, job: _Job) -> Any:
        browser = state.ensure_browser(self._launch_options())
        context_options: dict = {
            "locale": "fr-FR",
            "timezone_id": "Europe/Paris",
            "viewport": {"width": 1366, "height": 850},
            "ignore_https_errors": self._settings.browser_ignore_https_errors,
            "extra_http_headers": {"Accept-Language": "fr-FR,fr;q=0.9,en;q=0.6"},
        }
        if self._settings.browser_headless and state.user_agent:
            context_options["user_agent"] = state.user_agent
        if job.storage_state and job.storage_state.is_file():
            context_options["storage_state"] = str(job.storage_state)
        context = browser.new_context(**context_options)
        try:
            page = context.new_page()
            remaining_ms = max(2_000, (job.deadline - time.monotonic()) * 1000)
            page.set_default_navigation_timeout(remaining_ms)
            page.set_default_timeout(min(15_000, remaining_ms))
            result = job.fn(page)
            if job.save_state and job.storage_state:
                _write_storage_state(job.storage_state, context.storage_state())
            return result
        finally:
            with suppress(Exception):
                context.close()


def _write_storage_state(path: Path, state: dict) -> None:
    """Atomically persist cookies/localStorage for the next jobs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Helpers used inside browser jobs (they run in worker threads)
# ---------------------------------------------------------------------------


def is_challenge_page(title: str, html: str) -> bool:
    title = (title or "").strip().lower()
    if any(marker in title for marker in _CHALLENGE_TITLES):
        return True
    head = html[:200_000].lower()
    # A challenge page is small; a real page may embed the Cloudflare beacon.
    return len(html) < 150_000 and any(marker in head for marker in _CHALLENGE_MARKERS)


def wait_for_challenge(page: Any, max_wait_ms: int = 8_000) -> None:
    """Give a JS challenge a few seconds to resolve itself, else raise."""
    waited = 0
    while is_challenge_page(page.title(), page.content()):
        if waited >= max_wait_ms:
            raise ScraperBlockedError(f"anti-bot challenge on {page.url}")
        page.wait_for_timeout(500)
        waited += 500


def accept_cookies(page: Any) -> bool:
    """Click the consent banner's "accept" button if one is displayed."""
    for selector in _COOKIE_BUTTONS:
        try:
            button = page.locator(selector).first
            if button.is_visible():
                button.click(timeout=2_000)
                page.wait_for_timeout(300)
                return True
        except Exception:  # noqa: BLE001 - best effort
            continue
    return False


def collect_json_responses(page: Any, keywords: tuple[str, ...], sink: list,
                           max_payloads: int = 30, max_bytes: int = 3_000_000) -> None:
    """Record JSON API responses whose URL contains one of ``keywords``."""
    pattern = re.compile("|".join(re.escape(k) for k in keywords), re.IGNORECASE)

    def on_response(response: Any) -> None:
        try:
            if len(sink) >= max_payloads or response.status != 200:
                return
            if "json" not in (response.headers.get("content-type") or ""):
                return
            if not pattern.search(response.url):
                return
            body = response.body()
            if len(body) > max_bytes:
                return
            sink.append((response.url, json.loads(body)))
        except Exception:  # noqa: BLE001 - never break the page for a log
            return

    page.on("response", on_response)
