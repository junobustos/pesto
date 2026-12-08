"""Namespace access enforcement shared by REST endpoints and MCP tools.

Policy semantics (per namespace, per direction):
- ``"open"``  — any agent of the owning tenant may read/write.
- ``"grant"`` — the agent needs a grant row with the matching flag
  (``can_read`` for reads, ``can_write`` for writes).

Cross-tenant access is impossible regardless of policy: the store lookup is
tenant-scoped, so another tenant's namespace simply does not resolve.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Literal

from fastapi import HTTPException

if TYPE_CHECKING:
    from pesto_core.long_term.store import MemoryStore

AccessMode = Literal["read", "write"]

# Denial codes returned by check_namespace_access
INVALID = "invalid"
NOT_FOUND = "not_found"
FORBIDDEN = "forbidden"


async def check_namespace_access(
    store: "MemoryStore",
    tenant_id: str,
    namespace_id: str,
    agent_id: str,
    mode: AccessMode,
) -> str | None:
    """Return None if the agent may access the namespace, else a denial code.

    Codes: INVALID (malformed UUID), NOT_FOUND (no such namespace for this
    tenant), FORBIDDEN (policy is "grant" and the agent lacks the flag).
    """
    try:
        uuid.UUID(namespace_id)
    except ValueError:
        return INVALID
    access = await store.get_namespace_access(tenant_id, namespace_id, agent_id)
    if access is None:
        return NOT_FOUND
    policy = access["read_policy"] if mode == "read" else access["write_policy"]
    if policy == "open":
        return None
    allowed = access["can_read"] if mode == "read" else access["can_write"]
    return None if allowed else FORBIDDEN


async def require_namespace_access(
    store: "MemoryStore",
    tenant_id: str,
    namespace_id: str,
    agent_id: str,
    mode: AccessMode,
) -> None:
    """REST flavor: raise the appropriate HTTPException on denial."""
    code = await check_namespace_access(store, tenant_id, namespace_id, agent_id, mode)
    if code == INVALID:
        raise HTTPException(status_code=422, detail="Invalid namespace_id")
    if code == NOT_FOUND:
        raise HTTPException(status_code=404, detail="Namespace not found")
    if code == FORBIDDEN:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Agent '{agent_id}' does not have {mode} access to this namespace"
            ),
        )


def access_error_message(
    code: str, namespace_id: str, agent_id: str, mode: AccessMode
) -> str:
    """MCP flavor: human-readable error string for a denial code."""
    if code == INVALID:
        return f"Error: '{namespace_id}' is not a valid namespace UUID."
    if code == NOT_FOUND:
        return f"Error: namespace '{namespace_id}' not found."
    return (
        f"Error: agent '{agent_id}' does not have {mode} access to "
        f"namespace '{namespace_id}'. Grant access first."
    )
