"""Server configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass

from pesto_core.config import database_url as resolve_database_url
from pesto_core.config import sqlite_database_path, storage_backend


@dataclass(frozen=True)
class ServerConfig:
    database_url: str
    gemini_api_key: str | None = None
    host: str = "0.0.0.0"
    port: int = 8080
    lru_max_size: int = 1000
    default_requests_per_minute: int = 60
    storage_backend: str = "sqlite"
    sqlite_path: str = ""

    @classmethod
    def from_env(cls) -> ServerConfig:
        backend = storage_backend()
        database_url = resolve_database_url()
        if backend == "postgres" and not database_url:
            raise RuntimeError(
                "Postgres mode needs DATABASE_URL, PESTO_DATABASE_URL, "
                "or PESTO_DATABASE_PASSWORD_FILE"
            )
        return cls(
            database_url=database_url,
            gemini_api_key=os.environ.get("GEMINI_API_KEY"),
            host=os.environ.get("HOST", "0.0.0.0"),
            port=int(os.environ.get("PORT", "8080")),
            lru_max_size=int(os.environ.get("PESTO_LRU_MAX_SIZE", "1000")),
            default_requests_per_minute=int(os.environ.get("DEFAULT_RPM", "60")),
            storage_backend=backend,
            sqlite_path=str(sqlite_database_path()),
        )
