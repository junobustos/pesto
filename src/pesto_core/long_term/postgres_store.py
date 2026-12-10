"""Postgres + pgvector implementation of MemoryStore (SQLAlchemy async).

This module owns the engine lifecycle (connection URL, Alembic migrations,
pool disposal). The query surface lives in three sibling mixins, one per
storage protocol:

- ``_postgres_memory.PostgresMemoryOps``       — MemoryStorage
- ``_postgres_namespaces.PostgresNamespaceOps`` — NamespaceStorage
- ``_postgres_platform.PostgresPlatformOps``    — PlatformStorage
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine

from pesto_core.config import database_url

from ._postgres_inbox import PostgresInboxOps
from ._postgres_memory import PostgresMemoryOps
from ._postgres_namespaces import PostgresNamespaceOps
from ._postgres_platform import PostgresPlatformOps
from ._postgres_receipts import PostgresReceiptOps
from ._postgres_topics import PostgresTopicOps


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    for parent in Path(__file__).resolve().parents:
        env_file = parent / ".env"
        if env_file.is_file():
            load_dotenv(env_file)
            return


def _normalize_url(url: str) -> str:
    """Ensure the connection URL uses the postgresql+psycopg_async:// scheme."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg_async://" + url[len("postgres://") :]
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return "postgresql+psycopg_async://" + url[len("postgresql://") :]
    if url.startswith("postgresql+psycopg://") and "async" not in url:
        return "postgresql+psycopg_async://" + url[len("postgresql+psycopg://") :]
    return url


def _make_engine(connection_string: str | None, **kwargs: Any):
    """Build a SQLAlchemy async engine from a connection string or psycopg kwargs."""
    if connection_string is not None:
        return create_async_engine(
            _normalize_url(connection_string), pool_pre_ping=True
        )

    # Map psycopg3 connect kwargs to SQLAlchemy URL components
    kw = dict(kwargs)
    sa_url = URL.create(
        "postgresql+psycopg_async",
        username=kw.pop("user", kw.pop("username", None)),
        password=kw.pop("password", None),
        host=kw.pop("host", "localhost"),
        port=kw.pop("port", 5432),
        database=kw.pop("dbname", kw.pop("database", None)),
    )
    return create_async_engine(sa_url, pool_pre_ping=True, connect_args=kw)


def _find_alembic_ini() -> Path:
    # Working directory is reliable in Docker (WORKDIR /app) and local dev
    candidate = Path.cwd() / "alembic.ini"
    if candidate.exists():
        return candidate
    # Editable installs: walk up from source file
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "alembic.ini"
        if candidate.exists():
            return candidate
    raise FileNotFoundError("alembic.ini not found — run from the project root")


def _run_alembic_upgrade(url: str) -> None:
    """Run alembic upgrade head synchronously (called via asyncio.to_thread)."""
    from alembic import command
    from alembic.config import Config

    if not url:
        url = database_url()
    if not url:
        raise ValueError(
            "No database URL available for Alembic migrations — pass connection_string"
            " to PostgresMemoryStore or set DATABASE_URL / PESTO_DATABASE_URL"
        )
    cfg = Config(str(_find_alembic_ini()))
    cfg.set_main_option(
        "script_location", str(_find_alembic_ini().parent / "migrations")
    )
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(cfg, "head")


class PostgresMemoryStore(
    PostgresMemoryOps,
    PostgresTopicOps,
    PostgresNamespaceOps,
    PostgresPlatformOps,
    PostgresInboxOps,
    PostgresReceiptOps,
):
    """MemoryStore backed by Postgres with pgvector (SQLAlchemy async).

    Create the engine on init (synchronous), then call setup() or use
    ``async with PostgresMemoryStore(...) as store`` to create tables.
    Call ``await store.close()`` when done.
    """

    def __init__(
        self,
        *,
        connection_string: str | None = None,
        **connect_kwargs: Any,
    ) -> None:
        if connection_string is None and not connect_kwargs:
            _load_env()
            connection_string = database_url()
        if not connection_string and not connect_kwargs:
            raise ValueError(
                "PostgresMemoryStore requires connection_string"
                " or DATABASE_URL / PESTO_DATABASE_URL"
            )
        self._connection_string = connection_string
        self._engine = _make_engine(connection_string, **connect_kwargs)
        logger.debug("PostgresMemoryStore engine ready")

    async def setup(self) -> None:
        """Run Alembic migrations to bring schema to current version."""
        # Ensure the extension exists even when the baseline is already applied.
        # and extensions cannot be created inside a transaction.
        async with self._engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await asyncio.to_thread(_run_alembic_upgrade, self._connection_string or "")

    # -- context manager -----------------------------------------

    async def __aenter__(self) -> "PostgresMemoryStore":
        await self.setup()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    # -- connection lifecycle ------------------------------------

    async def close(self) -> None:
        """Dispose the engine connection pool (idempotent)."""
        await self._engine.dispose()
