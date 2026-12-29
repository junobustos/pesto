"""SQLite + sqlite-vec implementation of MemoryStore.

One database file, WAL mode, JSON1, and sqlite-vec cosine distance.
The query surface lives in sibling mixins, one per storage area.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import aiosqlite
import aiosqlite.core as aiosqlite_core
import sqlean
import sqlite_vec
from loguru import logger

from pesto_core.config import sqlite_database_path

from ._sqlite_engine import SqliteEngineShim
from ._sqlite_inbox import SqliteInboxOps
from ._sqlite_memory import SqliteMemoryOps
from ._sqlite_namespaces import SqliteNamespaceOps
from ._sqlite_platform import SqlitePlatformOps
from ._sqlite_receipts import SqliteReceiptOps
from ._sqlite_topics import SqliteTopicOps
from ._sqlite_util import utc_now
from .sqlite_schema import MIGRATIONS

# aiosqlite binds to the stdlib sqlite3 module. macOS Python builds ship
# SQLite without loadable extensions, so the store uses sqlean's SQLite.
aiosqlite_core.sqlite3 = sqlean


class SqliteMemoryStore(
    SqliteMemoryOps,
    SqliteTopicOps,
    SqliteNamespaceOps,
    SqlitePlatformOps,
    SqliteInboxOps,
    SqliteReceiptOps,
):
    """MemoryStore backed by one SQLite file and sqlite-vec.

    Call ``setup()`` or use ``async with SqliteMemoryStore(...) as store``.
    Call ``await store.close()`` when done.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else sqlite_database_path()
        self._conn: aiosqlite.Connection | None = None
        self._lock: asyncio.Lock | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._rebind_guard = threading.Lock()
        self._ready = False
        logger.debug("SqliteMemoryStore path={}", self._path)

    async def setup(self) -> None:
        """Open the database, enable WAL and sqlite-vec, apply migrations."""
        await self._bind_loop()

    async def _open(self) -> None:
        if self._ready and self._conn is not None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self._path)
        conn.row_factory = sqlean.Row
        await conn.enable_load_extension(True)
        await conn.load_extension(sqlite_vec.loadable_path())
        await conn.enable_load_extension(False)
        await conn.execute("PRAGMA foreign_keys = ON")
        await conn.execute("PRAGMA journal_mode = WAL")
        await conn.execute("PRAGMA busy_timeout = 5000")
        await conn.execute("PRAGMA synchronous = NORMAL")
        await self._migrate(conn)
        await conn.commit()
        self._conn = conn
        self._engine = SqliteEngineShim(self)
        self._ready = True

    async def _bind_loop(self) -> None:
        """aiosqlite and asyncio.Lock are bound to one event loop.

        Module-scoped test fixtures can open the store on one loop and run
        later tests on another. Rebind under a process lock so concurrent
        callers do not close the connection out from under each other.
        """
        loop = asyncio.get_running_loop()
        if self._loop is loop and self._lock is not None and self._conn is not None:
            return
        await asyncio.to_thread(self._rebind_guard.acquire)
        try:
            if self._loop is loop and self._lock is not None and self._conn is not None:
                return
            old = self._conn
            self._conn = None
            self._ready = False
            self._loop = loop
            self._lock = asyncio.Lock()
            if old is not None:
                try:
                    await old.close()
                except Exception:
                    pass
            await self._open()
        finally:
            self._rebind_guard.release()

    async def _migrate(self, conn: aiosqlite.Connection) -> None:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        applied = {
            row[0]
            for row in await (
                await conn.execute("SELECT version FROM schema_migrations")
            ).fetchall()
        }
        for version, script in MIGRATIONS:
            if version in applied:
                continue
            await conn.executescript(script)
            await conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, utc_now()),
            )

    async def __aenter__(self) -> "SqliteMemoryStore":
        await self.setup()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the database connection (idempotent)."""
        conn = self._conn
        self._conn = None
        self._ready = False
        if conn is not None:
            await conn.close()

    def _require(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("SqliteMemoryStore.setup() has not been called")
        return self._conn

    async def _read(self, fn):
        await self._bind_loop()
        async with self._lock:
            return await fn(self._require())

    async def _write(self, fn):
        await self._bind_loop()
        async with self._lock:
            conn = self._require()
            await conn.execute("BEGIN IMMEDIATE")
            try:
                result = await fn(conn)
                await conn.commit()
                return result
            except Exception:
                await conn.rollback()
                raise
