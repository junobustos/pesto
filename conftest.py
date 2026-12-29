"""Shared pytest configuration for SQLite and Postgres store backends."""

from __future__ import annotations

from tests.store_backend import STORE_BACKENDS


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "postgres: Postgres-only checks such as Alembic migration SQL",
    )


def pytest_report_header(config):
    return "store backends: " + ",".join(STORE_BACKENDS)
