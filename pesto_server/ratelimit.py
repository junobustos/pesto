"""Per-key rate limiting, shared by middleware and REST routes.

Counts usage_logs rows in the trailing 60-second window: by api_key_id for
authenticated requests. The limit is the key's requests_per_minute when set, else the
server-wide default.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException

if TYPE_CHECKING:
    from pesto_core.long_term.store import MemoryStore

    from .config import ServerConfig

RATE_LIMIT_WINDOW_SECONDS = 60


async def enforce_rate_limit(
    store: "MemoryStore",
    config: "ServerConfig",
    api_key_id: int,
    rpm_limit: int | None,
) -> None:
    """Raise HTTPException(429) with Retry-After when the caller is over budget."""
    effective_limit = (
        rpm_limit if rpm_limit is not None else config.default_requests_per_minute
    )
    count = await store.count_recent_requests(
        api_key_id, window_seconds=RATE_LIMIT_WINDOW_SECONDS
    )
    if count >= effective_limit:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Try again in 60 seconds.",
            headers={"Retry-After": str(RATE_LIMIT_WINDOW_SECONDS)},
        )
