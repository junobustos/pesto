"""Shared database configuration for the service, CLI, and maintenance scripts."""

import os
from pathlib import Path
from urllib.parse import quote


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
