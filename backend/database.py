"""SQLite persistence: search cache, price history, scraper monitoring, config.

A single aiosqlite connection is shared by the application (aiosqlite runs
every statement on its own thread, so concurrent coroutines are serialized
safely). The schema is versioned with ``PRAGMA user_version`` and upgraded
automatically at startup.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite

logger = logging.getLogger(__name__)

# Version 1 of the application kept its database at the project root.
LEGACY_DB_PATH = Path(__file__).resolve().parent.parent / "prixmalin.db"


def adopt_legacy_database(path: Path, legacy_path: Path = LEGACY_DB_PATH) -> bool:
    """Move the v1 database to its new location (keeps the saved settings)."""
    if path.exists() or not legacy_path.is_file() or path.resolve() == legacy_path.resolve():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    # The write-ahead log may hold the latest changes: it moves with the database.
    for suffix in ("-wal", "-shm"):
        journal = legacy_path.with_name(legacy_path.name + suffix)
        if journal.is_file():
            shutil.move(str(journal), str(path.with_name(path.name + suffix)))
    shutil.move(str(legacy_path), str(path))
    logger.info("Moved the database from %s to %s", legacy_path, path)
    return True


# Each entry upgrades the schema by one version. Never edit a released
# migration: append a new one instead.
MIGRATIONS: list[str] = [
    # v1 — versioned schema. The legacy cache table is dropped (it is only a
    # cache); app_config is kept so the saved postal code survives the upgrade.
    """
    CREATE TABLE IF NOT EXISTS app_config (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );

    DROP TABLE IF EXISTS search_cache;
    CREATE TABLE search_cache (
        cache_key TEXT PRIMARY KEY,
        store TEXT NOT NULL,
        query TEXT NOT NULL,
        location TEXT NOT NULL DEFAULT '',
        results_json TEXT NOT NULL,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL
    );
    CREATE INDEX idx_search_cache_expires ON search_cache(expires_at);

    CREATE TABLE price_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id TEXT NOT NULL,
        store TEXT NOT NULL,
        name TEXT NOT NULL,
        price REAL NOT NULL,
        unit_price REAL,
        unit TEXT,
        location TEXT NOT NULL DEFAULT '',
        observed_at REAL NOT NULL,
        observed_day TEXT NOT NULL
    );
    CREATE UNIQUE INDEX idx_price_history_day
        ON price_history(product_id, location, observed_day);
    CREATE INDEX idx_price_history_product
        ON price_history(product_id, observed_at);

    CREATE TABLE scraper_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        store TEXT NOT NULL,
        status TEXT NOT NULL,
        result_count INTEGER NOT NULL DEFAULT 0,
        duration_ms INTEGER NOT NULL,
        error TEXT,
        created_at REAL NOT NULL
    );
    CREATE INDEX idx_scraper_runs_store ON scraper_runs(store, created_at);
    """,
]

SCRAPER_RUNS_RETENTION_SECONDS = 30 * 24 * 3600


@dataclass
class CacheEntry:
    results: list[dict]
    created_at: float


@dataclass
class RunStats:
    store: str
    runs: int
    successes: int
    last_success_at: float | None
    last_status: str | None
    last_error: str | None


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> aiosqlite.Connection:
        if self._conn is not None:
            return self._conn
        async with self._lock:
            if self._conn is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                conn = await aiosqlite.connect(self.path)
                conn.row_factory = aiosqlite.Row
                await conn.execute("PRAGMA journal_mode=WAL")
                await conn.execute("PRAGMA synchronous=NORMAL")
                await conn.execute("PRAGMA busy_timeout=5000")
                await self._migrate(conn)
                self._conn = conn
        return self._conn

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @staticmethod
    async def _migrate(conn: aiosqlite.Connection) -> None:
        cursor = await conn.execute("PRAGMA user_version")
        row = await cursor.fetchone()
        version = row[0] if row else 0
        for index, script in enumerate(MIGRATIONS[version:], start=version + 1):
            logger.info("Applying database migration v%d", index)
            await conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {index};\nCOMMIT;")

    # --- Search cache -------------------------------------------------------

    async def get_cached(self, cache_key: str) -> CacheEntry | None:
        conn = await self.connect()
        cursor = await conn.execute(
            "SELECT results_json, created_at, expires_at FROM search_cache WHERE cache_key = ?",
            (cache_key,),
        )
        row = await cursor.fetchone()
        if row is None or row["expires_at"] <= time.time():
            return None
        try:
            results = json.loads(row["results_json"])
        except json.JSONDecodeError:
            return None
        return CacheEntry(results=results, created_at=row["created_at"])

    async def set_cached(
        self,
        cache_key: str,
        *,
        store: str,
        query: str,
        location: str,
        results: list[dict],
        ttl_seconds: int,
    ) -> None:
        if ttl_seconds <= 0:
            return
        conn = await self.connect()
        now = time.time()
        await conn.execute(
            """INSERT OR REPLACE INTO search_cache
               (cache_key, store, query, location, results_json, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (cache_key, store, query, location, json.dumps(results, default=str), now,
             now + ttl_seconds),
        )
        await conn.commit()

    async def purge_expired(self) -> int:
        conn = await self.connect()
        now = time.time()
        cursor = await conn.execute("DELETE FROM search_cache WHERE expires_at <= ?", (now,))
        deleted = cursor.rowcount
        await conn.execute(
            "DELETE FROM scraper_runs WHERE created_at < ?",
            (now - SCRAPER_RUNS_RETENTION_SECONDS,),
        )
        await conn.commit()
        return deleted

    async def clear_cache(self) -> None:
        conn = await self.connect()
        await conn.execute("DELETE FROM search_cache")
        await conn.commit()

    # --- Price history ------------------------------------------------------

    async def record_prices(self, rows: list[dict], location: str = "") -> None:
        """Store one price point per product, per location and per day."""
        if not rows:
            return
        conn = await self.connect()
        now = time.time()
        day = datetime.now(UTC).date().isoformat()
        await conn.executemany(
            """INSERT INTO price_history
               (product_id, store, name, price, unit_price, unit, location,
                observed_at, observed_day)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(product_id, location, observed_day) DO UPDATE SET
                   price = excluded.price,
                   unit_price = excluded.unit_price,
                   unit = excluded.unit,
                   name = excluded.name,
                   observed_at = excluded.observed_at""",
            [
                (r["id"], r["store"], r["name"], r["price"], r.get("unit_price"),
                 r.get("unit"), location, now, day)
                for r in rows
                if r.get("price") is not None
            ],
        )
        await conn.commit()

    async def get_price_history(self, product_id: str, location: str | None = None,
                                limit: int = 365) -> list[aiosqlite.Row]:
        conn = await self.connect()
        if location is None:
            cursor = await conn.execute(
                """SELECT * FROM price_history WHERE product_id = ?
                   ORDER BY observed_at DESC LIMIT ?""",
                (product_id, limit),
            )
        else:
            cursor = await conn.execute(
                """SELECT * FROM price_history WHERE product_id = ? AND location = ?
                   ORDER BY observed_at DESC LIMIT ?""",
                (product_id, location, limit),
            )
        rows = await cursor.fetchall()
        return list(reversed(rows))

    # --- Scraper monitoring -------------------------------------------------

    async def record_run(self, store: str, status: str, result_count: int,
                         duration_ms: int, error: str | None = None) -> None:
        conn = await self.connect()
        await conn.execute(
            """INSERT INTO scraper_runs (store, status, result_count, duration_ms, error, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (store, status, result_count, duration_ms, (error or "")[:500] or None, time.time()),
        )
        await conn.commit()

    async def run_stats(self, store: str, since_seconds: int = 24 * 3600) -> RunStats:
        conn = await self.connect()
        since = time.time() - since_seconds
        cursor = await conn.execute(
            """SELECT COUNT(*) AS runs,
                      SUM(CASE WHEN status IN ('ok', 'empty') THEN 1 ELSE 0 END) AS successes
               FROM scraper_runs WHERE store = ? AND created_at >= ?""",
            (store, since),
        )
        agg = await cursor.fetchone()
        cursor = await conn.execute(
            """SELECT MAX(created_at) AS ts FROM scraper_runs
               WHERE store = ? AND status = 'ok'""",
            (store,),
        )
        last_ok = await cursor.fetchone()
        cursor = await conn.execute(
            """SELECT status, error FROM scraper_runs WHERE store = ?
               ORDER BY created_at DESC LIMIT 1""",
            (store,),
        )
        last = await cursor.fetchone()
        return RunStats(
            store=store,
            runs=agg["runs"] or 0,
            successes=agg["successes"] or 0,
            last_success_at=last_ok["ts"] if last_ok else None,
            last_status=last["status"] if last else None,
            last_error=last["error"] if last else None,
        )

    # --- Key/value config ---------------------------------------------------

    async def get_config(self, key: str) -> str | None:
        conn = await self.connect()
        cursor = await conn.execute("SELECT value FROM app_config WHERE key = ?", (key,))
        row = await cursor.fetchone()
        return row["value"] if row else None

    async def set_config(self, key: str, value: str) -> None:
        conn = await self.connect()
        await conn.execute(
            "INSERT OR REPLACE INTO app_config (key, value) VALUES (?, ?)", (key, value)
        )
        await conn.commit()


_db: Database | None = None


def get_db() -> Database:
    """Return the application database (created on first use)."""
    global _db
    if _db is None:
        from backend.config import get_settings

        _db = Database(get_settings().database_path)
    return _db


def set_db(db: Database | None) -> None:
    """Replace the application database (used by tests)."""
    global _db
    _db = db


async def close_db() -> None:
    if _db is not None:
        await _db.close()
