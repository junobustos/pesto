"""Namespace management routes.

These authenticate in the middleware (same ContextVar path as ``/mcp``), so
handlers read the tenant via ``get_current_tenant_id()`` rather than a
``Depends`` parameter.
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from ..auth import get_bound_agent_id, get_current_tenant_id
from ..limits import max_agents_per_namespace
from ..state import get_app_state

router = APIRouter()


class CreateNamespaceRequest(BaseModel):
    name: str
    read_policy: Literal["grant", "open"] = "grant"
    write_policy: Literal["grant", "open"] = "grant"
    agents: list[str] = Field(default_factory=list)


class GrantAgentRequest(BaseModel):
    agent_id: str
    can_read: bool = True
    can_write: bool = True


def _require_admin() -> None:
    if get_bound_agent_id() is not None:
        raise HTTPException(status_code=403, detail="Tenant-admin key required")


def _require_uuid(namespace_id: str) -> None:
    try:
        uuid.UUID(namespace_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid namespace_id")


@router.get("/namespaces")
async def list_namespaces_endpoint():
    tenant_id = get_current_tenant_id()
    state = get_app_state()
    ns_list = await state.store.list_namespaces(tenant_id)
    return {"namespaces": ns_list}


@router.post("/namespaces", status_code=201)
async def create_namespace(body: CreateNamespaceRequest):
    _require_admin()
    state = get_app_state()
    tenant_id = get_current_tenant_id()
    agent_limit = max_agents_per_namespace()
    if len(body.agents) > agent_limit:
        raise HTTPException(
            status_code=422,
            detail=(f"A namespace may have at most {agent_limit} agents"),
        )
    try:
        if body.agents:
            result = await state.store.create_namespace_with_agents(
                tenant_id,
                body.name,
                body.read_policy,
                body.write_policy,
                body.agents,
            )
        else:
            result = await state.store.create_namespace(
                tenant_id, body.name, body.read_policy, body.write_policy
            )
            result["agents"] = []
    except IntegrityError:
        raise HTTPException(status_code=409, detail="Namespace name already exists")
    return result


@router.get("/namespaces/{namespace_id}/agents")
async def list_namespace_agents_endpoint(namespace_id: str):
    _require_uuid(namespace_id)
    state = get_app_state()
    tenant_id = get_current_tenant_id()
    ns = await state.store.get_namespace(tenant_id, namespace_id)
    if ns is None:
        raise HTTPException(status_code=404, detail="Namespace not found")
    agents = await state.store.list_namespace_agents(tenant_id, namespace_id)
    return {"agents": agents}


@router.post("/namespaces/{namespace_id}/agents", status_code=200)
async def grant_namespace_agent(namespace_id: str, body: GrantAgentRequest):
    _require_admin()
    _require_uuid(namespace_id)
    state = get_app_state()
    tenant_id = get_current_tenant_id()
    ns = await state.store.get_namespace(tenant_id, namespace_id)
    if ns is None:
        raise HTTPException(status_code=404, detail="Namespace not found")
    current = await state.store.list_namespace_agents(tenant_id, namespace_id)
    already = {m["agent_id"] for m in current}
    agent_limit = max_agents_per_namespace()
    if body.agent_id not in already and len(already) >= agent_limit:
        raise HTTPException(
            status_code=422,
            detail=(f"A namespace may have at most {agent_limit} agents"),
        )
    result = await state.store.grant_agent(
        namespace_id, body.agent_id, body.can_read, body.can_write
    )
    return result


@router.delete("/namespaces/{namespace_id}/agents/{agent_id}")
async def remove_namespace_agent_endpoint(namespace_id: str, agent_id: str):
    _require_admin()
    _require_uuid(namespace_id)
    state = get_app_state()
    tenant_id = get_current_tenant_id()
    ns = await state.store.get_namespace(tenant_id, namespace_id)
    if ns is None:
        raise HTTPException(status_code=404, detail="Namespace not found")
    removed = await state.store.remove_namespace_agent(
        tenant_id, namespace_id, agent_id
    )
    if not removed:
        raise HTTPException(status_code=404, detail="Agent not found in namespace")
    return {"removed": agent_id}


@router.delete("/namespaces/{namespace_id}")
async def delete_namespace_endpoint(namespace_id: str):
    _require_admin()
    _require_uuid(namespace_id)
    state = get_app_state()
    tenant_id = get_current_tenant_id()
    deleted = await state.store.delete_namespace(tenant_id, namespace_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Namespace not found")
    return {"deleted": namespace_id}
