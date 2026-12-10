"""User-facing REST routes: memories, queries, agents, tenant.

Auth here is per-request via ``Depends(authenticated_tenant)`` — unlike the
``/mcp`` and ``/namespaces`` paths, which authenticate in the middleware and
propagate the tenant through ContextVars.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from pesto_core.document.parsers import (
    MissingDependencyError,
    UnsupportedDocumentError,
    parse_document,
)
from pesto_core.long_term.schema import DREAM_AGENT_SENTINEL
from pesto_core.long_term.topics import TopicError

from ..access import require_namespace_access
from ..auth import (
    _bound_agent_id_var,
    authenticate,
    clean_agent_id,
    get_bound_agent_id,
    require_acting_agent,
)
from ..ratelimit import enforce_rate_limit
from ..state import get_app_state
from ..tool_impls import (
    MEMORY_BATCH_MAX,
    _resolve_topic_id,
    memory_receipt_impl,
    purge_memory_impl,
    restore_memory_impl,
    undelete_memory_impl,
    undo_supersede_impl,
)

router = APIRouter()


def _topic_http(exc: TopicError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


class ReasonBody(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class UndoSupersedeBody(BaseModel):
    newer_id: int
    older_id: int
    reason: str = Field(min_length=1, max_length=500)


class AddMemoryRequest(BaseModel):
    content: str
    agent_id: str | None = None
    namespace_id: str | None = None
    session_id: str | None = None
    topic_slug: str | None = None


class AddMemoriesBatchRequest(BaseModel):
    contents: list[str] = Field(min_length=1, max_length=MEMORY_BATCH_MAX)
    agent_id: str | None = None
    namespace_id: str | None = None
    session_id: str | None = None
    topic_slug: str | None = None


async def authenticated_tenant(request: Request) -> tuple[str, int]:
    """FastAPI dependency: validate auth + rate limit, return
    (tenant_id, api_key_id). Raises 401 on bad credentials, 429 over budget.

    Also records the key's bound agent (None for a tenant-admin key) for
    ``require_acting_agent``. Yielding resets that context when the
    request finishes.
    """
    state = get_app_state()
    record = await authenticate(request, state.store)
    await enforce_rate_limit(
        state.store, state.config, record.api_key_id, record.rpm_limit
    )
    token = _bound_agent_id_var.set(record.agent_id)
    try:
        yield record.tenant_id, record.api_key_id
    finally:
        _bound_agent_id_var.reset(token)


async def _log(tenant_id: str, tool: str, api_key_id: int) -> None:
    state = get_app_state()
    try:
        await state.store.log_usage(tenant_id, tool, api_key_id)
    except Exception:
        pass


@router.get("/memories/search")
async def memories_search(
    query: str,
    top_k: int = 5,
    agent_id: str | None = None,
    namespace_id: str | None = None,
    session_id: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, api_key_id = auth
    agent_id = require_acting_agent(agent_id)
    state = get_app_state()
    if namespace_id is not None:
        await require_namespace_access(
            state.store, tenant_id, namespace_id, agent_id, "read"
        )
    base = state.pool.get(tenant_id, agent_id)
    results = await base.retrieve_with_ids(
        query, top_k=top_k, namespace_id=namespace_id, session_id=session_id
    )
    if results:
        metadata = await state.store.get_action_metadata(
            tenant_id, [r["id"] for r in results]
        )
        for r in results:
            # metadata tuples are (salience, retrieval_count, created_at,
            # last_retrieved_at, replayed_at, confidence); index defensively
            # so a future tuple widening can't silently misalign a hardcoded
            # default.
            meta = metadata.get(r["id"])
            created_at = meta[2] if meta else None
            r["created_at"] = created_at.isoformat() if created_at else None
    asyncio.create_task(_log(tenant_id, "memories_search", api_key_id))
    return results


@router.get("/memories/{memory_id}/trace")
async def memory_trace_endpoint(
    memory_id: int,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _ = auth
    state = get_app_state()
    # Bound keys are limited to their own agent. None keeps a tenant-admin
    # key on the whole tenant. A miss and another agent's row are both 404.
    trace = await state.store.get_memory_trace(
        tenant_id, memory_id, agent_id=get_bound_agent_id()
    )
    if trace is None:
        raise HTTPException(status_code=404, detail=f"Memory {memory_id} not found")
    return trace


@router.get("/memories/{memory_id}/receipt")
async def memory_receipt_route(
    memory_id: int,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Who wrote this memory, what it replaced, and why later changes happened."""
    tenant_id, _api_key_id = auth
    bound = get_bound_agent_id()
    try:
        return await memory_receipt_impl(
            get_app_state().store,
            tenant_id,
            bound or "admin",
            memory_id,
            admin=bound is None,
        )
    except TopicError as exc:
        raise _topic_http(exc) from exc


async def _undo_call(memory_call):
    try:
        return await memory_call
    except TopicError as exc:
        raise _topic_http(exc) from exc


@router.post("/memories/{memory_id}/restore")
async def restore_memory_route(
    memory_id: int,
    body: ReasonBody,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Make an archived memory active again. Does not undelete it."""
    tenant_id, api_key_id = auth
    bound = get_bound_agent_id()
    return await _undo_call(
        restore_memory_impl(
            get_app_state().store,
            tenant_id,
            bound or "admin",
            memory_id,
            body.reason,
            admin=bound is None,
            actor_key_id=api_key_id,
        )
    )


@router.post("/memories/{memory_id}/undelete")
async def undelete_memory_route(
    memory_id: int,
    body: ReasonBody,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Clear a soft delete. An archived memory stays archived."""
    tenant_id, api_key_id = auth
    bound = get_bound_agent_id()
    return await _undo_call(
        undelete_memory_impl(
            get_app_state().store,
            tenant_id,
            bound or "admin",
            memory_id,
            body.reason,
            admin=bound is None,
            actor_key_id=api_key_id,
        )
    )


@router.post("/memories/supersede/undo")
async def undo_supersede_route(
    body: UndoSupersedeBody,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Reverse one supersedes link.

    The older memory becomes active again. The newer memory stays. Both
    receipts record this undo.
    """
    tenant_id, api_key_id = auth
    bound = get_bound_agent_id()
    return await _undo_call(
        undo_supersede_impl(
            get_app_state().store,
            tenant_id,
            bound or "admin",
            body.newer_id,
            body.older_id,
            body.reason,
            admin=bound is None,
            actor_key_id=api_key_id,
        )
    )


@router.post("/memories/{memory_id}/purge")
async def purge_memory_route(
    memory_id: int,
    body: ReasonBody,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Hard-delete a memory. The receipt trail keeps the text and the reason."""
    tenant_id, api_key_id = auth
    bound = get_bound_agent_id()
    return await _undo_call(
        purge_memory_impl(
            get_app_state().store,
            tenant_id,
            bound or "admin",
            memory_id,
            body.reason,
            admin=bound is None,
            actor_key_id=api_key_id,
        )
    )


@router.get("/queries")
async def list_queries_endpoint(
    limit: int = 50,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _ = auth
    state = get_app_state()
    limit = min(max(limit, 1), 200)
    return await state.store.list_queries(
        tenant_id, limit=limit, agent_id=get_bound_agent_id()
    )


@router.get("/memories")
async def list_recent_memories_endpoint(
    top_k: int = 10,
    agent_id: str | None = None,
    namespace_id: str | None = None,
    include_archived: bool = False,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Recent memories, newest first. Consolidated-away (archived) memories
    are hidden by default (ADR-015: dormant rows leave listings);
    ``include_archived=true`` is the explicit window into the archive."""
    tenant_id, api_key_id = auth
    agent_id = require_acting_agent(agent_id)
    state = get_app_state()
    if namespace_id is not None:
        await require_namespace_access(
            state.store, tenant_id, namespace_id, agent_id, "read"
        )
    rows = await state.store.list_recent_actions(
        tenant_id,
        top_k=top_k,
        agent_id=agent_id,
        namespace_id=namespace_id,
        include_archived=include_archived,
    )
    results = [
        {"id": r[0], "text": r[1], "created_at": r[2].isoformat() if r[2] else None}
        for r in rows
    ]
    asyncio.create_task(_log(tenant_id, "list_memories", api_key_id))
    return results


@router.get("/agents")
async def list_agents_endpoint(
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _ = auth
    state = get_app_state()
    bound = get_bound_agent_id()
    if bound is not None:
        return {"agents": [bound]}
    authors = await state.store.list_agents(tenant_id)
    known = set(authors)
    known.update(await state.store.list_key_agent_ids(tenant_id))
    known.update(await state.store.list_grant_agent_ids(tenant_id))
    known.discard(DREAM_AGENT_SENTINEL)
    known.discard(None)
    known.discard("")
    return {"agents": sorted(known)}


@router.delete("/agents/{agent_id}")
async def delete_agent_endpoint(
    agent_id: str,
    memories: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Two separate actions.

    No ``memories`` query (or an empty one) revokes this agent's keys and
    removes its grants. Every memory stays. ``memories=delete`` deletes only
    this agent's private memories. Keys, grants, and memories in a space stay.
    There is no route here that clears every memory.
    """
    if get_bound_agent_id() is not None:
        raise HTTPException(status_code=403, detail="Tenant-admin key required")
    if memories not in (None, "", "delete"):
        raise HTTPException(status_code=422, detail="memories must be delete")
    try:
        agent_id = clean_agent_id(agent_id)
    except HTTPException:
        raise
    if not agent_id or agent_id == DREAM_AGENT_SENTINEL:
        raise HTTPException(status_code=422, detail="Invalid agent_id")
    tenant_id, api_key_id = auth
    state = get_app_state()
    keys_revoked = 0
    grants_removed = 0
    private_deleted = 0
    if memories == "delete":
        private_deleted = await state.store.delete_private_memories(tenant_id, agent_id)
    else:
        keys_revoked = await state.store.revoke_agent_keys(tenant_id, agent_id)
        grants_removed = await state.store.remove_agent_grants(tenant_id, agent_id)
    asyncio.create_task(_log(tenant_id, "delete_agent", api_key_id))
    return {
        "agent_id": agent_id,
        "keys_revoked": keys_revoked,
        "grants_removed": grants_removed,
        "private_memories_deleted": private_deleted,
    }


@router.get("/tenant")
async def get_tenant_endpoint(
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _ = auth
    bound = get_bound_agent_id()
    return {
        "tenant_id": tenant_id,
        "agent_id": bound,
        "key_scope": "agent" if bound else "tenant",
    }


@router.post("/memories", status_code=202)
async def add_memory_endpoint(
    body: AddMemoryRequest,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Accepts the memory into the write pipeline (202 = queued, not yet
    durable); decomposition and persistence happen in the background."""
    tenant_id, api_key_id = auth
    agent_id = require_acting_agent(body.agent_id)
    state = get_app_state()
    if body.namespace_id is not None:
        await require_namespace_access(
            state.store, tenant_id, body.namespace_id, agent_id, "write"
        )
    try:
        topic_id = await _resolve_topic_id(
            state.store, tenant_id, body.namespace_id, body.topic_slug
        )
    except TopicError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    base = state.pool.get(tenant_id, agent_id)
    add_kwargs = {}
    if topic_id is not None:
        add_kwargs["topic_id"] = topic_id
    await base.add(
        body.content,
        namespace_id=body.namespace_id,
        session_id=body.session_id,
        source="rest",
        api_key_id=api_key_id,
        **add_kwargs,
    )
    asyncio.create_task(_log(tenant_id, "add_memory", api_key_id))
    return {"queued": True}


class RederiveRequest(BaseModel):
    agent_id: str | None = None
    namespace_id: str | None = None
    after_id: int = Field(default=0, ge=0)
    limit: int = Field(default=25, ge=1, le=100)


@router.post("/memories/rederive")
async def rederive_memories_endpoint(
    body: RederiveRequest,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Re-extract frames and rebuild links for live memories. Nothing is deleted.

    Pages with after_id so a caller can resume. Keeps each action id, text,
    created_at, pin, retrieval counters, and namespace. Requires a tenant-admin
    key and a configured model, same as dream.
    """
    if get_bound_agent_id() is not None:
        raise HTTPException(status_code=403, detail="Tenant-admin key required")
    tenant_id, api_key_id = auth
    agent_id = require_acting_agent(body.agent_id)
    state = get_app_state()
    if body.namespace_id is not None:
        await require_namespace_access(
            state.store, tenant_id, body.namespace_id, agent_id, "write"
        )
    base = state.pool.get(tenant_id, agent_id)
    if base._llm_client is None:
        raise HTTPException(
            status_code=503, detail="Rebuild requires a configured model"
        )
    from pesto_core.long_term.rederive import rederive_batch

    scope_agent = None if body.namespace_id is not None else agent_id
    result = await rederive_batch(
        state.store,
        base.embedder,
        base._llm_client,
        tenant_id,
        agent_id=scope_agent,
        namespace_id=body.namespace_id,
        after_id=body.after_id,
        limit=body.limit,
    )
    asyncio.create_task(_log(tenant_id, "rederive_memories", api_key_id))
    return result


@router.post("/memories/batch", status_code=202)
async def add_memories_batch_endpoint(
    body: AddMemoriesBatchRequest,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Queue up to MEMORY_BATCH_MAX memories in one call (202 = queued).

    The namespace write ACL is checked once for the whole batch; enqueue
    order is persist order."""
    tenant_id, api_key_id = auth
    agent_id = require_acting_agent(body.agent_id)
    state = get_app_state()
    if body.namespace_id is not None:
        await require_namespace_access(
            state.store, tenant_id, body.namespace_id, agent_id, "write"
        )
    try:
        topic_id = await _resolve_topic_id(
            state.store, tenant_id, body.namespace_id, body.topic_slug
        )
    except TopicError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    base = state.pool.get(tenant_id, agent_id)
    add_kwargs = {}
    if topic_id is not None:
        add_kwargs["topic_id"] = topic_id
    queued = await base.add_many(
        body.contents,
        namespace_id=body.namespace_id,
        session_id=body.session_id,
        source="rest",
        api_key_id=api_key_id,
        **add_kwargs,
    )
    asyncio.create_task(_log(tenant_id, "add_memories_batch", api_key_id))
    return {"queued": queued}


@router.post("/documents", status_code=202)
async def add_document_endpoint(
    file: UploadFile = File(...),
    agent_id: str | None = Form(None),
    namespace_id: str | None = Form(None),
    session_id: str | None = Form(None),
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Upload a document (PDF/DOCX/PPTX/text) to ingest as memories (ADR-009).

    Parses the file to text at the edge, then enqueues it as a durable document
    work item (202 = queued). Recursive decomposition into atomic, context-
    enriched memories happens in the background — call back via search once the
    write pipeline has drained."""
    tenant_id, api_key_id = auth
    agent_id = require_acting_agent(agent_id)
    state = get_app_state()
    if namespace_id is not None:
        await require_namespace_access(
            state.store, tenant_id, namespace_id, agent_id, "write"
        )

    data = await file.read()
    try:
        text = parse_document(file.filename or "", data)
    except UnsupportedDocumentError as e:
        raise HTTPException(status_code=415, detail=str(e)) from e
    except MissingDependencyError as e:  # server missing an optional parser dep
        raise HTTPException(status_code=503, detail=str(e)) from e

    if not text.strip():
        raise HTTPException(
            status_code=422, detail="No extractable text in the document"
        )

    base = state.pool.get(tenant_id, agent_id)
    await base.add_document(
        text,
        namespace_id=namespace_id,
        session_id=session_id,
        source="rest",
        api_key_id=api_key_id,
    )
    asyncio.create_task(_log(tenant_id, "add_document", api_key_id))
    return {"queued": True, "filename": file.filename, "chars": len(text)}


@router.delete("/memories/{memory_id}")
async def delete_memory_endpoint(
    memory_id: int,
    reason: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Soft-delete a memory. It leaves search and can be restored.

    ``reason`` is stored on the receipt. Omit it and the trail says
    "Deleted." Purge is ``POST /memories/{id}/purge``.
    """
    tenant_id, api_key_id = auth
    state = get_app_state()
    bound = get_bound_agent_id()
    deleted = await state.store.delete_memory(
        tenant_id,
        memory_id,
        agent_id=bound,
        reason=reason,
        actor_agent=bound or "admin",
        actor_key_id=api_key_id,
    )
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Memory {memory_id} not found")
    asyncio.create_task(_log(tenant_id, "delete_memory", api_key_id))
    return {"deleted": memory_id}


@router.delete("/memories")
async def clear_memories_endpoint(
    agent_id: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, api_key_id = auth
    agent_id = require_acting_agent(agent_id)
    state = get_app_state()
    n = await state.store.delete_all_memories(tenant_id, agent_id=agent_id)
    asyncio.create_task(_log(tenant_id, "clear_memories", api_key_id))
    return {"cleared": n}
