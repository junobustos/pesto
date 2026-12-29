"""Shared storage configuration for the service, CLI, and maintenance scripts."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote

from pesto_core.paths import sqlite_path as default_sqlite_path

_BACKENDS = ("sqlite", "postgres")


def database_url() -> str:
    """Prefer an explicit URL; otherwise read the Compose password file."""
    explicit = os.environ.get("PESTO_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if explicit:
        return explicit
    password_file = os.environ.get("PESTO_DATABASE_PASSWORD_FILE")
    if not password_file:
        return ""
    password = Path(password_file).read_text().strip()
    if not password:
        raise ValueError("Database password file is empty")
    user = quote(os.environ.get("PESTO_DB_USER", "pesto"), safe="")
    database = quote(os.environ.get("PESTO_DB_NAME", "pesto"), safe="")
    host = os.environ.get("PESTO_DB_HOST", "localhost")
    port = int(os.environ.get("PESTO_DB_PORT", "5432"))
    return f"postgresql://{user}:{quote(password, safe='')}@{host}:{port}/{database}"


def storage_backend() -> str:
    """Return ``sqlite`` or ``postgres``.

    ``PESTO_STORAGE_BACKEND`` wins when set. Otherwise a database URL
    (``PESTO_DATABASE_URL``, ``DATABASE_URL``, or the Compose password file)
    selects Postgres. With neither, the default is SQLite.
    """
    explicit = os.environ.get("PESTO_STORAGE_BACKEND", "").strip().lower()
    if explicit:
        if explicit not in _BACKENDS:
            raise ValueError(
                f"Unknown PESTO_STORAGE_BACKEND {explicit!r}; "
                f"expected one of {_BACKENDS}."
            )
        return explicit
    if database_url():
        return "postgres"
    return "sqlite"


def sqlite_database_path() -> Path:
    """Configured SQLite file. Creates no directories."""
    return default_sqlite_path()
