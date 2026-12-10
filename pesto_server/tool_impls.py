"""Transport-agnostic implementations of the MCP tools.

Both transports register the same tools but resolve auth differently:
- ``tools.py`` (HTTP ``/mcp``) reads the tenant/API key from ContextVars set by
  the auth middleware.
- ``stdio.py`` reads ``PESTO_API_KEY`` (same binding as HTTP) or, when
  ``PESTO_STDIO_AUTH=local``, ``PESTO_TENANT_ID`` with no key.

To keep the two transports from drifting, each tool's behaviour lives here as a
pure function taking its dependencies explicitly (``store``, ``pool``,
``tenant_id``, ``api_key_id``). The transport modules are thin wrappers that
resolve those four values their own way and call the matching ``*_impl``.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING

from fastmcp.exceptions import ToolError
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from pesto_core.long_term.topics import TopicError, validate_gist_text
from pesto_core.memory_base.schemas import MemoryProvenance

from .access import access_error_message, check_namespace_access
from .trace import emit_trace

if TYPE_CHECKING:
    from pesto_core.long_term.store import MemoryStore

    from .instances import MemoryBasePool

# Batch caps — single source of truth, imported by both the MCP tools and the
# REST batch endpoint.
MEMORY_BATCH_MAX = 100
# Documents are far heavier than memories: each one fans out into a recursive
# tree of background work items (ADR-009), so this cap is deliberately small.
DOCUMENT_BATCH_MAX = 20


async def _safe_log_usage(
    store: "MemoryStore", tenant_id: str, tool: str, api_key_id: int | None
) -> None:
    """Log a tool call. Swallows all exceptions — best-effort, fire-and-forget."""
    try:
        await store.log_usage(tenant_id, tool, api_key_id)
    except Exception:
        pass


def _scope(agent_id: str, namespace_id: str | None) -> str:
    return f"namespace={namespace_id}" if namespace_id else f"agent={agent_id}"


def _parse_provenance(
    provenance: dict | None,
) -> tuple["MemoryProvenance | None", str | None]:
    """Validate a caller-supplied provenance dict (ADR-017).

    Returns (model, None) on success or (None, error_string) on invalid input
    — matching the add tools' error-string contract."""
    if provenance is None:
        return None, None
    try:
        return MemoryProvenance.model_validate(provenance), None
    except ValidationError as exc:
        issues = "; ".join(
            f"{'.'.join(str(loc) for loc in e['loc'])}: {e['msg']}"
            for e in exc.errors()
        )
        return None, f"Error: invalid provenance — {issues}"


def _provenance_prefix(result: dict) -> str:
    """Render a result's epistemic provenance as a bracketed text prefix.

    Same opt-in annotation pattern as ``include_attribution`` — the no-IDs
    invariant holds; a result with no provenance claim gets no prefix."""
    source_type = result.get("source_type")
    confidence = result.get("confidence")
    if source_type is None and confidence is None:
        return ""
    parts = [f"source={source_type or 'unspecified'}"]
    if confidence is not None:
        parts.append(f"confidence={confidence:.2f}")
    if result.get("verified"):
        parts.append("verified")
    return "[" + " ".join(parts) + "] "


async def add_memory_impl(
    store: "MemoryStore",
    pool: "MemoryBasePool",
    tenant_id: str,
    api_key_id: int | None,
    content: str,
    agent_id: str = "default",
    namespace_id: str | None = None,
    session_id: str | None = None,
    provenance: dict | None = None,
    topic_slug: str | None = None,
) -> str:
    """Queue a single memory. Returns a confirmation string, or an error string
    if the agent lacks write access to ``namespace_id`` or ``provenance`` is
    invalid. ``provenance`` (ADR-017) is the caller's epistemic claim
    (source_type/source_id/confidence/evidence_count/verified).
    ``topic_slug`` attaches the persisted memory to that topic. It requires
    ``namespace_id`` and is resolved before the ack, then applied by the
    inbox worker in the same transaction as the action insert."""
    started = time.monotonic()
    prov, prov_error = _parse_provenance(provenance)
    if prov_error is not None:
        return prov_error
    if namespace_id is not None:
        code = await check_namespace_access(
            store, tenant_id, namespace_id, agent_id, "write"
        )
        if code is not None:
            return access_error_message(code, namespace_id, agent_id, "write")
    try:
        topic_id = await _resolve_topic_id(store, tenant_id, namespace_id, topic_slug)
    except TopicError as exc:
        return f"Error: {exc.detail}"
    base = pool.get(tenant_id, agent_id)
    add_kwargs = {}
    if topic_id is not None:
        add_kwargs["topic_id"] = topic_id
    await base.add(
        content,
        namespace_id=namespace_id,
        session_id=session_id,
        source="add_memory",
        provenance=prov,
        api_key_id=api_key_id,
        **add_kwargs,
    )
    asyncio.create_task(_safe_log_usage(store, tenant_id, "add_memory", api_key_id))
    emit_trace(
        "add_memory",
        tenant_id=tenant_id,
        agent_id=agent_id,
        namespace_id=namespace_id,
        session_id=session_id,
        duration_ms=round((time.monotonic() - started) * 1000),
        queued=1,
    )
    return f"Memory queued for tenant={tenant_id}, {_scope(agent_id, namespace_id)}."


async def search_memory_impl(
    store: "MemoryStore",
    pool: "MemoryBasePool",
    tenant_id: str,
    api_key_id: int | None,
    query: str,
    top_k: int = 5,
    agent_id: str = "default",
    namespace_id: str | None = None,
    session_id: str | None = None,
    include_attribution: bool = False,
    include_provenance: bool = False,
) -> list[str]:
    """Retrieve matching memory texts. Raises ``ToolError`` if the agent lacks
    read access to ``namespace_id``.

    ``include_attribution=True`` prefixes each text with the authoring agent
    (``[from <agent>] ...``) — provenance only, never memory ids (the no-IDs
    invariant holds). ``include_provenance=True`` (ADR-017) prefixes each
    text with its epistemic claim (``[source=sensor confidence=0.85] ...``);
    results with no claim get no prefix. Both default off so existing
    consumers see no change."""
    started = time.monotonic()
    if namespace_id is not None:
        code = await check_namespace_access(
            store, tenant_id, namespace_id, agent_id, "read"
        )
        if code is not None:
            raise ToolError(access_error_message(code, namespace_id, agent_id, "read"))
    base = pool.get(tenant_id, agent_id)
    # with_ids so the trace event carries action ids (LIT-039); same pipeline,
    # same ranking — the tool response stays a plain list of texts.
    ranked = await base.retrieve_with_ids(
        query, top_k=top_k, namespace_id=namespace_id, session_id=session_id
    )
    asyncio.create_task(_safe_log_usage(store, tenant_id, "search_memory", api_key_id))
    emit_trace(
        "search_memory",
        tenant_id=tenant_id,
        agent_id=agent_id,
        namespace_id=namespace_id,
        session_id=session_id,
        duration_ms=round((time.monotonic() - started) * 1000),
        query=query,
        top_k=top_k,
        result_count=len(ranked),
        result_action_ids=[r["id"] for r in ranked],
    )
    out = []
    for r in ranked:
        text = r["text"]
        if include_provenance:
            text = f"{_provenance_prefix(r)}{text}"
        if include_attribution:
            text = f"[from {r.get('source_agent_id') or 'unknown'}] {text}"
        out.append(text)
    return out


_NAMESPACE_POLICIES = frozenset({"grant", "open"})


async def create_namespace_impl(
    store: "MemoryStore",
    tenant_id: str,
    api_key_id: int | None,
    name: str,
    read_policy: str = "grant",
    write_policy: str = "grant",
    *,
    admin: bool,
) -> dict:
    """Create a namespace for this tenant.

    Matches ``POST /namespaces``: a key bound to an agent is rejected, policies
    are ``grant`` or ``open``, and a duplicate name is an error. The returned
    dict includes ``namespace_id`` and an empty ``agents`` list.
    """
    if not admin:
        raise ToolError("Tenant-admin key required")
    cleaned = name.strip()
    if not cleaned:
        raise ToolError("Enter a namespace name")
    if (
        read_policy not in _NAMESPACE_POLICIES
        or write_policy not in _NAMESPACE_POLICIES
    ):
        raise ToolError("read_policy and write_policy must be open or grant")
    try:
        created = await store.create_namespace(
            tenant_id, cleaned, read_policy, write_policy
        )
    except IntegrityError as exc:
        raise ToolError("Namespace name already exists") from exc
    created["agents"] = []
    asyncio.create_task(
        _safe_log_usage(store, tenant_id, "create_namespace", api_key_id)
    )
    return created


async def list_namespaces_impl(
    store: "MemoryStore",
    tenant_id: str,
    api_key_id: int | None,
) -> dict:
    """List this tenant's namespaces. Matches ``GET /namespaces``."""
    namespaces = await store.list_namespaces(tenant_id)
    asyncio.create_task(
        _safe_log_usage(store, tenant_id, "list_namespaces", api_key_id)
    )
    return {"namespaces": namespaces}


async def add_documents_impl(
    store: "MemoryStore",
    pool: "MemoryBasePool",
    tenant_id: str,
    api_key_id: int | None,
    documents: Sequence[str],
    agent_id: str = "default",
    namespace_id: str | None = None,
    session_id: str | None = None,
    provenance: dict | None = None,
) -> str:
    """Queue a batch of already-extracted document texts for recursive
    decomposition (ADR-009). Returns a confirmation string, or an error string
    on invalid input / missing write access to ``namespace_id``.
    ``provenance`` (ADR-017) is document-level and applies to every persisted
    leaf of every document in the batch."""
    started = time.monotonic()
    prov, prov_error = _parse_provenance(provenance)
    if prov_error is not None:
        return prov_error
    if not documents:
        return "Error: no documents provided."
    if len(documents) > DOCUMENT_BATCH_MAX:
        return (
            f"Error: too many documents ({len(documents)}); "
            f"max is {DOCUMENT_BATCH_MAX} per call."
        )
    if namespace_id is not None:
        code = await check_namespace_access(
            store, tenant_id, namespace_id, agent_id, "write"
        )
        if code is not None:
            return access_error_message(code, namespace_id, agent_id, "write")
    base = pool.get(tenant_id, agent_id)
    for text in documents:
        await base.add_document(
            text,
            namespace_id=namespace_id,
            session_id=session_id,
            source="add_documents",
            provenance=prov,
            api_key_id=api_key_id,
        )
    asyncio.create_task(_safe_log_usage(store, tenant_id, "add_documents", api_key_id))
    emit_trace(
        "add_documents",
        tenant_id=tenant_id,
        agent_id=agent_id,
        namespace_id=namespace_id,
        session_id=session_id,
        duration_ms=round((time.monotonic() - started) * 1000),
        queued=len(documents),
    )
    return (
        f"Queued {len(documents)} documents for tenant={tenant_id}, "
        f"{_scope(agent_id, namespace_id)}."
    )


async def add_memories_batch_impl(
    store: "MemoryStore",
    pool: "MemoryBasePool",
    tenant_id: str,
    api_key_id: int | None,
    contents: Sequence[str],
    agent_id: str = "default",
    namespace_id: str | None = None,
    session_id: str | None = None,
    provenance: dict | None = None,
    topic_slug: str | None = None,
) -> str:
    """Queue a batch of memories in order. Returns a confirmation string, or an
    error string on invalid input / missing write access to ``namespace_id``.
    ``provenance`` (ADR-017) applies to every memory in the batch.
    ``topic_slug`` attaches every memory in the batch to that topic."""
    started = time.monotonic()
    prov, prov_error = _parse_provenance(provenance)
    if prov_error is not None:
        return prov_error
    if not contents:
        return "Error: no memories provided."
    if len(contents) > MEMORY_BATCH_MAX:
        return (
            f"Error: too many memories ({len(contents)}); "
            f"max is {MEMORY_BATCH_MAX} per call."
        )
    if namespace_id is not None:
        code = await check_namespace_access(
            store, tenant_id, namespace_id, agent_id, "write"
        )
        if code is not None:
            return access_error_message(code, namespace_id, agent_id, "write")
    try:
        topic_id = await _resolve_topic_id(store, tenant_id, namespace_id, topic_slug)
    except TopicError as exc:
        return f"Error: {exc.detail}"
    base = pool.get(tenant_id, agent_id)
    add_kwargs = {}
    if topic_id is not None:
        add_kwargs["topic_id"] = topic_id
    queued = await base.add_many(
        contents,
        namespace_id=namespace_id,
        session_id=session_id,
        source="add_memories_batch",
        provenance=prov,
        api_key_id=api_key_id,
        **add_kwargs,
    )
    asyncio.create_task(
        _safe_log_usage(store, tenant_id, "add_memories_batch", api_key_id)
    )
    emit_trace(
        "add_memories_batch",
        tenant_id=tenant_id,
        agent_id=agent_id,
        namespace_id=namespace_id,
        session_id=session_id,
        duration_ms=round((time.monotonic() - started) * 1000),
        queued=queued,
    )
    return (
        f"Queued {queued} memories for tenant={tenant_id}, "
        f"{_scope(agent_id, namespace_id)}."
    )


async def dream_impl(
    store: "MemoryStore",
    pool: "MemoryBasePool",
    tenant_id: str,
    api_key_id: int | None,
    agent_id: str = "default",
    namespace_id: str | None = None,
    session_id: str | None = None,
    *,
    _reservation=None,
    _prestarted: bool = False,
) -> dict:
    """Run one consolidation + forgetting pass (ADR-015) for the caller's scope.

    Admin/ops trigger for the dream worker: NREM consolidates aging clusters
    into gists (demoting sources only behind the replay-validation gate) and REM
    discovers links. Scoped to the caller's own agent, or a namespace they can
    write to. Returns the pass report. The primary driver is the idle scheduler;
    this tool is the explicit, on-demand path."""
    started = time.monotonic()
    if namespace_id is not None:
        code = await check_namespace_access(
            store, tenant_id, namespace_id, agent_id, "write"
        )
        if code is not None:
            return {
                "error": access_error_message(code, namespace_id, agent_id, "write")
            }
    base = pool.get(tenant_id, agent_id)
    if _reservation is None:
        report = await base.dream(namespace_id=namespace_id)
    else:
        report = await base.dream(
            namespace_id=namespace_id,
            _reservation=_reservation,
            _prestarted=_prestarted,
        )
    asyncio.create_task(_safe_log_usage(store, tenant_id, "dream", api_key_id))
    emit_trace(
        "dream",
        tenant_id=tenant_id,
        agent_id=agent_id,
        namespace_id=namespace_id,
        session_id=session_id,
        duration_ms=round((time.monotonic() - started) * 1000),
        gists_created=report.get("gists_created", 0),
        memories_demoted=report.get("memories_demoted", 0),
        links_added=report.get("links_added", 0),
    )
    return report


def topic_error_text(exc: TopicError) -> str:
    """MCP-facing text for a TopicError, including the winning revision."""
    if exc.gist_revision is None:
        return exc.detail
    return f"{exc.detail} (current gist_revision={exc.gist_revision})"


async def _resolve_topic_id(
    store: "MemoryStore",
    tenant_id: str,
    namespace_id: str | None,
    topic_slug: str | None,
) -> int | None:
    """Topic id to attach, or None when no slug was given. Raises TopicError."""
    if topic_slug is None:
        return None
    if namespace_id is None:
        raise TopicError("topic_slug requires namespace_id", status_code=422)
    found = await store.find_topic(tenant_id, namespace_id, topic_slug)
    if found is None:
        raise TopicError(f"topic '{topic_slug}' not found", status_code=404)
    return found["topic_id"]


async def _require_namespace(
    store: "MemoryStore",
    tenant_id: str,
    namespace_id: str | None,
    agent_id: str,
    mode: str,
) -> str:
    if not namespace_id:
        raise TopicError("namespace_id is required", status_code=422)
    code = await check_namespace_access(store, tenant_id, namespace_id, agent_id, mode)
    if code == "invalid":
        raise TopicError("namespace_id is not a valid UUID", status_code=422)
    if code == "not_found":
        raise TopicError("namespace not found", status_code=404)
    if code == "forbidden":
        raise TopicError(
            f"agent '{agent_id}' does not have {mode} access to this namespace",
            status_code=403,
        )
    return namespace_id


async def _agent_can_write_action(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    row: dict,
) -> bool:
    """True when this agent may change the memory."""
    namespace_id = row["namespace_id"]
    if namespace_id is None:
        return row["agent_id"] == agent_id
    code = await check_namespace_access(
        store, tenant_id, namespace_id, agent_id, "write"
    )
    return code is None


async def _require_actions_writable(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    action_ids: list[int],
) -> None:
    """The acting agent may write every listed memory (same scope).

    A missing id and an id this agent cannot write both raise 404 with the
    same detail, so a guessed id does not reveal that another agent's memory
    exists. Two memories the agent can write, but in different scopes, are
    still a 422.
    """
    rows = await store.describe_actions(tenant_id, action_ids)
    if {row["id"] for row in rows} != set(action_ids):
        raise TopicError("memory not found", status_code=404)
    for row in rows:
        if not await _agent_can_write_action(store, tenant_id, agent_id, row):
            raise TopicError("memory not found", status_code=404)
    namespaces = {row["namespace_id"] for row in rows}
    if len(namespaces) != 1:
        raise TopicError(
            "both memories must belong to the same namespace scope",
            status_code=422,
        )


async def create_topic_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    namespace_id: str | None,
    slug: str,
    *,
    title: str | None = None,
    pinned: bool = False,
    allow_dream_overwrite: bool = False,
) -> dict:
    namespace_id = await _require_namespace(
        store, tenant_id, namespace_id, agent_id, "write"
    )
    return await store.create_topic(
        tenant_id,
        namespace_id,
        slug,
        agent_id,
        title=title,
        pinned=pinned,
        allow_dream_overwrite=allow_dream_overwrite,
    )


async def update_topic_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    namespace_id: str | None,
    slug: str,
    *,
    new_slug: str | None = None,
    title: str | None = None,
    update_title: bool = False,
    allow_dream_overwrite: bool | None = None,
    update_allow_dream_overwrite: bool = False,
) -> dict:
    namespace_id = await _require_namespace(
        store, tenant_id, namespace_id, agent_id, "write"
    )
    return await store.update_topic(
        tenant_id,
        namespace_id,
        slug,
        new_slug=new_slug,
        title=title,
        update_title=update_title,
        allow_dream_overwrite=allow_dream_overwrite,
        update_allow_dream_overwrite=update_allow_dream_overwrite,
    )


async def set_topic_pinned_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    namespace_id: str | None,
    slug: str,
    pinned: bool,
) -> dict:
    namespace_id = await _require_namespace(
        store, tenant_id, namespace_id, agent_id, "write"
    )
    return await store.set_topic_pinned(tenant_id, namespace_id, slug, pinned)


async def set_topic_gist_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    namespace_id: str | None,
    slug: str,
    gist: str,
    expected_revision: int,
    embedder=None,
) -> dict:
    namespace_id = await _require_namespace(
        store, tenant_id, namespace_id, agent_id, "write"
    )
    cleaned = validate_gist_text(gist)
    embedding = None
    if embedder is not None:
        embedding = list((await embedder.embed_batch([cleaned]))[0])
    return await store.set_topic_gist(
        tenant_id,
        namespace_id,
        slug,
        cleaned,
        expected_revision,
        agent_id,
        text_embedding=embedding,
        origin="manual",
    )


async def rebuild_topic_gist_impl(
    store: "MemoryStore",
    pool: "MemoryBasePool",
    tenant_id: str,
    agent_id: str,
    namespace_id: str | None,
    slug: str,
) -> dict:
    """Rebuild one topic's gist now. Requires write access and an LLM.

    Uses the same lease and compare-and-swap path as a namespace dream pass.
    A pinned or manually set gist is left in place unless the topic opted in.
    """
    from pesto_core.long_term.consolidation.topic_rebuild import TopicRebuilder

    namespace_id = await _require_namespace(
        store, tenant_id, namespace_id, agent_id, "write"
    )
    base = pool.get(tenant_id, agent_id)
    if base._llm_client is None:
        raise TopicError(
            "rebuilding a gist requires an LLM client",
            status_code=503,
        )
    rebuilder = TopicRebuilder(
        store,
        base.embedder,
        base._llm_client,
        tenant_id,
        agent_id=agent_id,
    )
    return await rebuilder.rebuild_slug(namespace_id, slug)


async def get_topic_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    namespace_id: str | None,
    slug: str,
) -> dict:
    """Exact topic lookup. Reads Postgres only — no LLM and no embedding."""
    namespace_id = await _require_namespace(
        store, tenant_id, namespace_id, agent_id, "read"
    )
    page = await store.get_topic(tenant_id, namespace_id, slug)
    if page is None:
        raise TopicError("topic not found", status_code=404)
    return page


async def list_topics_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    namespace_id: str | None,
) -> dict:
    namespace_id = await _require_namespace(
        store, tenant_id, namespace_id, agent_id, "read"
    )
    return {"topics": await store.list_topics(tenant_id, namespace_id)}


async def set_memory_pinned_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    action_id: int,
    pinned: bool,
) -> dict:
    await _require_actions_writable(store, tenant_id, agent_id, [action_id])
    updated = await store.set_memory_pinned(tenant_id, action_id, pinned)
    if not updated:
        raise TopicError("memory not found", status_code=404)
    return {"action_id": action_id, "pinned": pinned}


async def add_relation_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    from_action_id: int,
    to_action_id: int,
    relation_type: str,
) -> dict:
    await _require_actions_writable(
        store, tenant_id, agent_id, [from_action_id, to_action_id]
    )
    return await store.add_relation(
        tenant_id, from_action_id, to_action_id, relation_type, agent_id
    )


def _memory_missing(memory_id: int) -> TopicError:
    return TopicError(f"Memory {memory_id} not found", status_code=404)


async def _authorize_memory(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    *,
    memory_id: int,
    namespace_id: str | None,
    owner_agent_id: str | None,
    mode: str,
) -> None:
    """Read or write check for one memory.

    A private memory is visible only to its author. A Space memory follows
    that Space's read or write policy. A tenant-admin caller does not use
    this helper.
    """
    if namespace_id is None:
        if owner_agent_id != agent_id:
            raise _memory_missing(memory_id)
        return
    code = await check_namespace_access(store, tenant_id, namespace_id, agent_id, mode)
    if code == "forbidden":
        raise TopicError(
            f"Agent '{agent_id}' does not have {mode} access to this namespace",
            status_code=403,
        )
    if code is not None:
        raise _memory_missing(memory_id)


def _reason_or_422(reason: str) -> str:
    text = reason.strip()
    if not text:
        raise TopicError("reason is required", status_code=422)
    if len(text) > 500:
        raise TopicError("reason must be at most 500 characters", status_code=422)
    return text


async def memory_receipt_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    memory_id: int,
    *,
    admin: bool,
) -> dict:
    receipt = await store.get_memory_receipt(tenant_id, memory_id)
    if receipt is None:
        raise _memory_missing(memory_id)
    if not admin:
        await _authorize_memory(
            store,
            tenant_id,
            agent_id,
            memory_id=memory_id,
            namespace_id=receipt["namespace_id"],
            owner_agent_id=receipt["agent_id"],
            mode="read",
        )
    return receipt


async def _load_writable(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    memory_ids: list[int],
    *,
    admin: bool,
) -> None:
    rows = await store.describe_actions(tenant_id, memory_ids)
    found = {row["id"]: row for row in rows}
    for memory_id in memory_ids:
        row = found.get(memory_id)
        if row is None:
            raise _memory_missing(memory_id)
        if admin:
            continue
        await _authorize_memory(
            store,
            tenant_id,
            agent_id,
            memory_id=memory_id,
            namespace_id=row["namespace_id"],
            owner_agent_id=row["agent_id"],
            mode="write",
        )


async def restore_memory_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    memory_id: int,
    reason: str,
    *,
    admin: bool,
    actor_key_id: int | None,
) -> dict:
    reason = _reason_or_422(reason)
    await _load_writable(store, tenant_id, agent_id, [memory_id], admin=admin)
    restored = await store.restore_memory(
        tenant_id,
        memory_id,
        reason=reason,
        actor_agent="admin" if admin else agent_id,
        actor_key_id=actor_key_id,
    )
    if not restored:
        raise TopicError("memory is not archived", status_code=409)
    return {"restored": memory_id}


async def undelete_memory_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    memory_id: int,
    reason: str,
    *,
    admin: bool,
    actor_key_id: int | None,
) -> dict:
    reason = _reason_or_422(reason)
    await _load_writable(store, tenant_id, agent_id, [memory_id], admin=admin)
    restored = await store.undelete_memory(
        tenant_id,
        memory_id,
        reason=reason,
        actor_agent="admin" if admin else agent_id,
        actor_key_id=actor_key_id,
    )
    if not restored:
        raise TopicError("memory is not deleted", status_code=409)
    return {"undeleted": memory_id}


async def undo_supersede_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    newer_id: int,
    older_id: int,
    reason: str,
    *,
    admin: bool,
    actor_key_id: int | None,
) -> dict:
    reason = _reason_or_422(reason)
    await _load_writable(store, tenant_id, agent_id, [newer_id, older_id], admin=admin)
    result = await store.undo_supersede(
        tenant_id,
        newer_id,
        older_id,
        reason=reason,
        actor_agent="admin" if admin else agent_id,
        actor_key_id=actor_key_id,
    )
    if result is None:
        raise TopicError("supersede link not found", status_code=404)
    return result


async def purge_memory_impl(
    store: "MemoryStore",
    tenant_id: str,
    agent_id: str,
    memory_id: int,
    reason: str,
    *,
    admin: bool,
    actor_key_id: int | None,
) -> dict:
    """Hard-delete one memory. Only a tenant-admin key may do this.

    A bound agent, including one with write access to the Space or the
    author of a private memory, is refused. The receipt keeps the reason
    and drops the memory text.
    """
    reason = _reason_or_422(reason)
    if not admin:
        raise TopicError("Tenant-admin key required", status_code=403)
    await _load_writable(store, tenant_id, agent_id, [memory_id], admin=True)
    purged = await store.purge_memory(
        tenant_id,
        memory_id,
        reason=reason,
        actor_agent="admin" if admin else agent_id,
        actor_key_id=actor_key_id,
    )
    if not purged:
        raise _memory_missing(memory_id)
    return {"purged": memory_id}
