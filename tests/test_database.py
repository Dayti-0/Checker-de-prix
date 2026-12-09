"""SQLite layer: migrations, cache expiry, price history, monitoring."""

import sqlite3
import time

import pytest

from backend import database as database_module
from backend.database import MIGRATIONS, Database, adopt_legacy_database

pytestmark = pytest.mark.anyio


async def test_legacy_database_is_upgraded_and_keeps_settings(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:  # schema of version 1 of the application
        conn.executescript("""
            CREATE TABLE search_cache (id INTEGER PRIMARY KEY, query TEXT, store TEXT,
                                       results_json TEXT, created_at TIMESTAMP,
                                       UNIQUE(query, store));
            CREATE TABLE app_config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO search_cache (query, store, results_json) VALUES ('lait', 'aldi', '[]');
            INSERT INTO app_config VALUES ('postal_code', '34000');
        """)
    db = Database(path)
    try:
        assert await db.get_config("postal_code") == "34000"
        conn = await db.connect()
        version = (await (await conn.execute("PRAGMA user_version")).fetchone())[0]
        assert version == len(MIGRATIONS)
        assert await db.get_cached("aldi||lait") is None
    finally:
        await db.close()
    # Re-opening an up-to-date database applies nothing.
    again = Database(path)
    try:
        assert await again.get_config("postal_code") == "34000"
    finally:
        await again.close()


async def test_cache_roundtrip_and_expiry(db, monkeypatch):
    await db.set_cached("aldi||huile", store="aldi", query="huile", location="",
                        results=[{"name": "Huile"}], ttl_seconds=60)
    entry = await db.get_cached("aldi||huile")
    assert entry is not None and entry.results == [{"name": "Huile"}]

    await db.set_cached("aldi||sel", store="aldi", query="sel", location="", results=[], ttl_seconds=0)
    assert await db.get_cached("aldi||sel") is None  # TTL 0 = never cached

    now = time.time()
    monkeypatch.setattr(database_module.time, "time", lambda: now + 120)
    assert await db.get_cached("aldi||huile") is None
    assert await db.purge_expired() == 1


async def test_price_history_keeps_one_point_per_day(db):
    row = {"id": "aldi:1", "store": "aldi", "name": "Huile", "price": 2.49,
           "unit_price": 2.49, "unit": "L"}
    await db.record_prices([row], location="")
    await db.record_prices([{**row, "price": 2.29}], location="")
    await db.record_prices([{**row, "price": 2.59}], location="34000")
    await db.record_prices([{**row, "id": "aldi:2", "price": None}])
    assert [r["price"] for r in await db.get_price_history("aldi:1", location="")] == [2.29]
    assert len(await db.get_price_history("aldi:1")) == 2
    assert await db.get_price_history("aldi:2") == []


async def test_run_stats(db):
    await db.record_run("aldi", "error", 0, 120, "HTTP 502")
    await db.record_run("aldi", "ok", 12, 340)
    await db.record_run("aldi", "blocked", 0, 80, "x" * 1000)
    stats = await db.run_stats("aldi")
    assert (stats.runs, stats.successes, stats.last_status) == (3, 1, "blocked")
    assert stats.last_success_at is not None
    assert len(stats.last_error) == 500
    empty = await db.run_stats("carrefour")
    assert (empty.runs, empty.successes, empty.last_status, empty.last_success_at) == (0, 0, None, None)


def test_adopt_legacy_database(tmp_path):
    legacy = tmp_path / "prixmalin.db"
    target = tmp_path / "data" / "prixmalin.db"
    assert adopt_legacy_database(target, legacy) is False  # nothing to move
    legacy.write_bytes(b"SQLite format 3\x00")
    (tmp_path / "prixmalin.db-wal").write_bytes(b"wal")
    assert adopt_legacy_database(target, legacy) is True
    assert target.read_bytes().startswith(b"SQLite") and not legacy.exists()
    assert (target.parent / "prixmalin.db-wal").read_bytes() == b"wal"
    legacy.write_bytes(b"other")
    assert adopt_legacy_database(target, legacy) is False  # never overwrite the current database
    assert legacy.exists()
