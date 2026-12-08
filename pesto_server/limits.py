"""Configurable abuse caps for namespaces and API keys.

Defaults are high enough for a shared namespace of 10–20 agents, each with
its own key, and still bounded so a caller cannot mint unbounded rows.
"""

from __future__ import annotations

import os

from fastapi import HTTPException

DEFAULT_MAX_AGENTS_PER_NAMESPACE = 32
DEFAULT_MAX_ACTIVE_KEYS_PER_TENANT = 64
LIMIT_CEILING = 500


def _positive_int(env_name: str, default: int) -> int:
    raw = os.environ.get(env_name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        value = None
    if value is None or value < 1 or value > LIMIT_CEILING:
        raise HTTPException(
            status_code=500,
            detail=(f"{env_name} must be an integer between 1 and {LIMIT_CEILING}"),
        )
    return value


def max_agents_per_namespace() -> int:
    """Agents that may hold grants in one namespace."""
    return _positive_int(
        "PESTO_MAX_AGENTS_PER_NAMESPACE", DEFAULT_MAX_AGENTS_PER_NAMESPACE
    )


def max_active_keys_per_tenant() -> int:
    """Unrevoked API keys a tenant may hold at once."""
    return _positive_int(
        "PESTO_MAX_ACTIVE_KEYS_PER_TENANT", DEFAULT_MAX_ACTIVE_KEYS_PER_TENANT
    )
