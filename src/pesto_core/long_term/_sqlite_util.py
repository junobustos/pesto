"""Shared helpers for the SQLite memory store."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import sqlite_vec

PROTECTED_SQL = """(
    {alias}.pinned_at IS NOT NULL
    OR {alias}.id IN (
        SELECT current_gist_id FROM topics
        WHERE tenant_id = ?
          AND pinned_at IS NOT NULL
          AND current_gist_id IS NOT NULL
    )
)"""


def utc_now() -> str:
    """UTC timestamp stored as ISO-8601 text."""
    return datetime.now(UTC).isoformat()


def parse_dt(value: Any) -> datetime | None:
    """Parse a stored timestamp into an aware datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def iso(value: Any) -> str | None:
    parsed = parse_dt(value)
    if parsed is None:
        return None
    return parsed.isoformat()


def dump_json(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value)


def load_json(value: Any) -> Any:
    if value is None or value == "":
        return None
    if isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def as_bool(value: Any) -> bool:
    return bool(value)


def pack_embedding(values: list[float] | None) -> bytes | None:
    if values is None:
        return None
    return sqlite_vec.serialize_float32(values)


def placeholders(count: int) -> str:
    return ",".join("?" for _ in range(count))


def protected_sql(alias: str = "actions") -> str:
    return PROTECTED_SQL.format(alias=alias)


def scope_sql(
    alias: str,
    *,
    agent_id: str | None,
    namespace_id: str | None,
) -> tuple[str, list[Any]]:
    """SQL fragment and params for namespace or private-agent scope."""
    if namespace_id is not None:
        return f" AND {alias}.namespace_id = ?", [namespace_id]
    if agent_id is not None:
        return (
            f" AND {alias}.agent_id = ? AND {alias}.namespace_id IS NULL",
            [agent_id],
        )
    return "", []
