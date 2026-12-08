"""Local credentials, configuration precedence, and migration URL safety."""

from pathlib import Path
from unittest.mock import patch

import pytest

from pesto_core.config import database_url
from pesto_core.long_term.postgres_store import _run_alembic_upgrade
from scripts.init_secrets import initialize


def test_password_initialized_once_without_disclosure(tmp_path, capsys):
    initialize(tmp_path)
    path = tmp_path / "postgres_password"
    first = path.read_text()
    assert len(first.strip()) >= 32
    assert path.stat().st_mode & 0o777 == 0o600
    initialize(tmp_path)
    assert path.read_text() == first
    assert first.strip() not in capsys.readouterr().out


def test_empty_existing_password_is_not_silently_replaced(tmp_path):
    (tmp_path / "postgres_password").touch()
    with pytest.raises(RuntimeError, match="empty"):
        initialize(tmp_path)


def test_database_secret_is_url_encoded_and_explicit_url_wins(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("PESTO_DATABASE_URL", raising=False)
    secret = tmp_path / "password"
    secret.write_text("a@b%/c\n")
    monkeypatch.setenv("PESTO_DATABASE_PASSWORD_FILE", str(secret))
    assert database_url() == "postgresql://pesto:a%40b%25%2Fc@localhost:5432/pesto"
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/explicit")
    assert database_url() == "postgresql://localhost/explicit"
    monkeypatch.setenv("PESTO_DATABASE_URL", "postgresql://localhost/pesto-wins")
    assert database_url() == "postgresql://localhost/pesto-wins"


def test_migrations_resolve_from_other_directory_and_preserve_percent(
    tmp_path,
    monkeypatch,
):
    monkeypatch.chdir(tmp_path)
    url = "postgresql://pesto:a%40b@localhost/pesto"
    with patch("alembic.command.upgrade") as upgrade:
        _run_alembic_upgrade(url)
    config, target = upgrade.call_args.args
    assert target == "head"
    assert config.get_main_option("sqlalchemy.url") == url
    expected = Path(__file__).resolve().parents[2] / "migrations"
    assert Path(config.get_main_option("script_location")) == expected
