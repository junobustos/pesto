"""Self-service API keys (LIT-074).

An existing X-API-Key can mint, list, and revoke keys for its own tenant only.
Create the first key locally with scripts/create_api_key.py. New keys resolve
to the same tenant as the key that created them.

A key is bound to one agent unless it is a tenant-admin key. Admin callers
may mint either kind. A bound caller may mint only another key for itself.
Omitting ``agent_id`` on an admin caller still mints a tenant-admin key so
existing clients keep working.

Auth style matches ``routes/memories.py`` (per-request Depends; the
``/keys`` prefix is outside the middleware-auth path list).
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import get_bound_agent_id
from ..limits import max_active_keys_per_tenant
from ..state import get_app_state
from .memories import _log, authenticated_tenant

router = APIRouter(prefix="/keys")


class MintKeyRequest(BaseModel):
    label: str = Field(default="", max_length=255)
    agent_id: str | None = Field(default=None, max_length=255)
    tenant_admin: bool = False


def _mint_target(body: MintKeyRequest) -> str | None:
    """Agent to bind, or None for a tenant-admin key. Raises 4xx on refusal."""
    agent_id = body.agent_id.strip() if body.agent_id else None
    if not agent_id:
        agent_id = None
    if body.tenant_admin and agent_id is not None:
        raise HTTPException(
            status_code=422,
            detail="A tenant-admin key cannot also be bound to an agent_id",
        )
    bound = get_bound_agent_id()
    if bound is None:
        # Admin caller, agent omitted: tenant-admin key (previous behavior).
        return None if body.tenant_admin or agent_id is None else agent_id
    if body.tenant_admin:
        raise HTTPException(
            status_code=403,
            detail=(
                f"API key is bound to agent '{bound}' and cannot mint a "
                "tenant-admin key"
            ),
        )
    if agent_id is not None and agent_id != bound:
        raise HTTPException(
            status_code=403,
            detail=(
                f"API key is bound to agent '{bound}' and cannot mint a key "
                f"for agent '{agent_id}'"
            ),
        )
    return bound


@router.post("", status_code=201)
async def mint_key(
    body: MintKeyRequest,
    auth: tuple[str, int | None] = Depends(authenticated_tenant),
):
    """Mint a key for the caller's tenant. The plaintext is returned exactly
    once and only its SHA-256 is stored."""
    tenant_id, api_key_id = auth
    target_agent = _mint_target(body)
    state = get_app_state()

    active = [
        k for k in await state.store.list_api_keys(tenant_id) if not k["revoked_at"]
    ]
    key_limit = max_active_keys_per_tenant()
    if len(active) >= key_limit:
        raise HTTPException(
            status_code=409,
            detail=(f"Key limit reached ({key_limit} active) — revoke one first"),
        )

    raw_key = "lk_" + secrets.token_urlsafe(32)
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    try:
        created_id = await state.store.create_api_key(
            tenant_id,
            key_hash,
            body.label or "self-service",
            agent_id=target_agent,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    keys = await state.store.list_api_keys(tenant_id)
    minted = next((key for key in keys if key["id"] == created_id), None)

    asyncio.create_task(_log(tenant_id, "mint_key", api_key_id))
    return {"api_key": raw_key, "key": minted}


@router.get("")
async def list_keys(
    auth: tuple[str, int | None] = Depends(authenticated_tenant),
):
    tenant_id, _ = auth
    state = get_app_state()
    keys = await state.store.list_api_keys(tenant_id)
    bound = get_bound_agent_id()
    return {"keys": [k for k in keys if bound is None or k["agent_id"] == bound]}


@router.delete("/{key_id}")
async def revoke_key(
    key_id: int,
    auth: tuple[str, int | None] = Depends(authenticated_tenant),
):
    tenant_id, api_key_id = auth
    state = get_app_state()
    bound = get_bound_agent_id()
    if bound is None:
        revoked = await state.store.revoke_tenant_api_key(tenant_id, key_id)
    else:
        revoked = await state.store.revoke_tenant_api_key(
            tenant_id, key_id, agent_id=bound
        )
    if not revoked:
        raise HTTPException(
            status_code=404,
            detail=f"Key {key_id} not found for this tenant (or already revoked)",
        )
    asyncio.create_task(_log(tenant_id, "revoke_key", api_key_id))
    return {"revoked": key_id}
