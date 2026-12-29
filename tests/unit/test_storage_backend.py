"""Default storage selection and the SQLite data directory."""

from pathlib import Path

from pesto_core.config import storage_backend
from pesto_core.paths import sqlite_path, user_data_dir


def test_sqlite_is_the_default_backend(monkeypatch):
    monkeypatch.delenv("PESTO_STORAGE_BACKEND", raising=False)
    monkeypatch.delenv("PESTO_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("PESTO_DATABASE_PASSWORD_FILE", raising=False)
    assert storage_backend() == "sqlite"


def test_database_url_selects_postgres(monkeypatch):
    monkeypatch.delenv("PESTO_STORAGE_BACKEND", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://pesto@127.0.0.1:5432/pesto")
    assert storage_backend() == "postgres"


def test_explicit_backend_wins_over_database_url(monkeypatch):
    monkeypatch.setenv("PESTO_STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("DATABASE_URL", "postgresql://pesto@127.0.0.1:5432/pesto")
    assert storage_backend() == "sqlite"


def test_sqlite_path_override(monkeypatch, tmp_path):
    target = tmp_path / "custom.db"
    monkeypatch.setenv("PESTO_SQLITE_PATH", str(target))
    assert sqlite_path() == target


def test_data_dir_override(monkeypatch, tmp_path):
    monkeypatch.setenv("PESTO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PESTO_SQLITE_PATH", raising=False)
    assert user_data_dir() == Path(tmp_path)
    assert sqlite_path() == Path(tmp_path) / "pesto.db"


async def test_sqlite_store_loads_sqlite_vec(tmp_path):
    from pesto_core.long_term.sqlite_store import SqliteMemoryStore

    store = SqliteMemoryStore(tmp_path / "pesto.db")
    await store.setup()
    try:
        row = await (await store._require().execute("SELECT vec_version()")).fetchone()
        assert row is not None
        assert str(row[0]).startswith("v")
    finally:
        await store.close()
