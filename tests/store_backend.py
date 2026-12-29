"""Open a disposable store for integration tests on SQLite or Postgres."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


def selected_backends() -> tuple[str, ...]:
    raw = os.environ.get("PESTO_TEST_BACKENDS", "").strip()
    if raw:
        backends = tuple(part.strip() for part in raw.split(",") if part.strip())
    else:
        backends = ("sqlite", "postgres") if DATABASE_URL else ("sqlite",)
    unknown = [name for name in backends if name not in {"sqlite", "postgres"}]
    if unknown:
        raise ValueError(f"Unknown PESTO_TEST_BACKENDS values: {unknown}")
    return backends


STORE_BACKENDS = selected_backends()


def skip_if_backend_unavailable(backend: str) -> None:
    if backend == "postgres" and not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")


async def open_test_store(backend: str, directory: Path):
    """Create, set up, and return a store for ``backend``."""
    skip_if_backend_unavailable(backend)
    if backend == "postgres":
        os.environ["PESTO_STORAGE_BACKEND"] = "postgres"
        from pesto_core.long_term.postgres_store import PostgresMemoryStore

        store = PostgresMemoryStore(connection_string=DATABASE_URL)
        await store.setup()
        return store
    from pesto_core.long_term.sqlite_store import SqliteMemoryStore

    path = Path(directory) / f"pesto-{uuid.uuid4().hex}.db"
    os.environ["PESTO_STORAGE_BACKEND"] = "sqlite"
    os.environ["PESTO_SQLITE_PATH"] = str(path)
    store = SqliteMemoryStore(path)
    await store.setup()
    return store
