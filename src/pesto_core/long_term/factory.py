"""Open the configured memory store.

SQLite is the default. Postgres is used when a database URL is set or
``PESTO_STORAGE_BACKEND=postgres``.
"""

from __future__ import annotations

from pathlib import Path

from pesto_core.config import database_url, sqlite_database_path, storage_backend


def open_memory_store(
    *,
    connection_string: str | None = None,
    sqlite_path: str | Path | None = None,
):
    """Return an unopened store for the selected backend.

    Call ``await store.setup()`` before use. ``connection_string`` is the
    Postgres URL. ``sqlite_path`` overrides the SQLite file.
    """
    backend = storage_backend()
    if backend == "postgres":
        from pesto_core.long_term.postgres_store import PostgresMemoryStore

        url = connection_string if connection_string is not None else database_url()
        return PostgresMemoryStore(connection_string=url or None)
    from pesto_core.long_term.sqlite_store import SqliteMemoryStore

    path = sqlite_path if sqlite_path is not None else sqlite_database_path()
    return SqliteMemoryStore(path)
