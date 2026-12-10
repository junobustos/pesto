"""Stdio transport for a local MCP client.

Stdout is the MCP stream. Configuration errors go to stderr and the process
exits before it speaks the protocol.

The process refuses to start until authentication is explicit:

- ``PESTO_API_KEY`` — hashed and looked up like HTTP ``X-API-Key``. The tenant
  is the key's tenant. A bound key may act only as that agent; omit
  ``agent_id`` to do so. A tenant-admin key may name any agent. Calls count
  toward the key's rate limit. If ``PESTO_TENANT_ID`` is also set, it must
  match the key's tenant.
- ``PESTO_STDIO_AUTH=local`` — the previous unauthenticated behavior. The
  tenant is ``PESTO_TENANT_ID`` (default ``default``) and a tool may name any
  agent. This trusts the local process. Do not combine it with
  ``PESTO_API_KEY``.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import NoReturn

from fastapi import HTTPException
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from pesto_core.long_term.topics import TopicError

from .auth import AgentBindingError, lookup_api_key_record, resolve_agent_id
from .ratelimit import enforce_rate_limit
from .state import build_production_state
from .tool_impls import (
    add_documents_impl,
    add_memories_batch_impl,
    add_memory_impl,
    add_relation_impl,
    create_namespace_impl,
    create_topic_impl,
    dream_impl,
    get_topic_impl,
    list_namespaces_impl,
    list_topics_impl,
    memory_receipt_impl,
    purge_memory_impl,
    rebuild_topic_gist_impl,
    restore_memory_impl,
    search_memory_impl,
    set_memory_pinned_impl,
    set_topic_gist_impl,
    set_topic_pinned_impl,
    topic_error_text,
    undelete_memory_impl,
    undo_supersede_impl,
    update_topic_impl,
)

STDIO_AUTH_REQUIRED = (
    "pesto stdio: refusing to start without authentication.\n"
    "Set PESTO_API_KEY to an API key for this database. The tenant is the "
    "key's tenant. A key bound to an agent can act only as that agent; omit "
    "agent_id to do so. A tenant-admin key can act as any agent. Calls count "
    "toward the key's rate limit.\n"
    "To keep the previous unauthenticated behavior (full access to "
    "PESTO_TENANT_ID, any agent_id), set PESTO_STDIO_AUTH=local. That trusts "
    "the local process. Do not combine it with PESTO_API_KEY.\n"
)


class StdioAuthError(Exception):
    """Stdio was not given a usable authentication choice."""


@dataclass(frozen=True)
class StdioAuthConfig:
    """What ``_run`` should do before it opens the MCP stream.

    ``mode`` is ``local`` or ``key``. ``tenant_id`` is the local-mode tenant,
    or the key-mode value of ``PESTO_TENANT_ID`` when that variable is set.
    """

    mode: str
    api_key: str | None = None
    tenant_id: str | None = None


@dataclass(frozen=True)
class StdioIdentity:
    """The tenant, key, and agent binding for this process."""

    tenant_id: str
    api_key_id: int | None
    bound_agent_id: str | None
    rpm_limit: int | None


def stdio_auth_from_env(
    environ: Mapping[str, str] | None = None,
) -> StdioAuthConfig:
    """Choose local trust or an API key. Does not touch the database.

    Raises ``StdioAuthError`` when the variables are missing or contradict
    each other. The message is safe to print: it never includes a key.
    """
    env = os.environ if environ is None else environ
    mode = env.get("PESTO_STDIO_AUTH", "").strip().lower()
    api_key = env.get("PESTO_API_KEY", "").strip()
    tenant_id = env.get("PESTO_TENANT_ID", "").strip()
    if mode not in ("", "local", "key"):
        raise StdioAuthError("pesto stdio: PESTO_STDIO_AUTH must be 'local' or 'key'.")
    if mode == "local":
        if api_key:
            raise StdioAuthError(
                "pesto stdio: PESTO_STDIO_AUTH=local cannot be combined with "
                "PESTO_API_KEY. Unset one of them."
            )
        return StdioAuthConfig(mode="local", tenant_id=tenant_id or "default")
    if not api_key:
        raise StdioAuthError(STDIO_AUTH_REQUIRED)
    return StdioAuthConfig(mode="key", api_key=api_key, tenant_id=tenant_id or None)


async def authenticate_stdio(store, config: StdioAuthConfig) -> StdioIdentity:
    """Turn a parsed config into a tenant and binding. Raises ``StdioAuthError``."""
    if config.mode == "local":
        return StdioIdentity(
            tenant_id=config.tenant_id or "default",
            api_key_id=None,
            bound_agent_id=None,
            rpm_limit=None,
        )
    if not config.api_key:
        raise StdioAuthError(STDIO_AUTH_REQUIRED)
    record = await lookup_api_key_record(store, config.api_key)
    if record is None:
        raise StdioAuthError("pesto stdio: invalid PESTO_API_KEY")
    if config.tenant_id is not None and config.tenant_id != record.tenant_id:
        raise StdioAuthError(
            "pesto stdio: PESTO_TENANT_ID does not match the API key's tenant. "
            "With PESTO_API_KEY set, the tenant comes from the key. Unset "
            "PESTO_TENANT_ID or set it to that tenant."
        )
    return StdioIdentity(
        tenant_id=record.tenant_id,
        api_key_id=record.api_key_id,
        bound_agent_id=record.agent_id,
        rpm_limit=record.rpm_limit,
    )


def _stdio_auth_failure(exc: StdioAuthError) -> NoReturn:
    print(str(exc), file=sys.stderr)
    raise SystemExit(1)


async def _topic_call(awaitable):
    try:
        return await awaitable
    except TopicError as exc:
        raise ToolError(topic_error_text(exc)) from exc


async def _charge_stdio_key() -> None:
    """Count this call toward the key's rate limit. Local mode has no key."""
    state = _get_state()
    api_key_id = state.get("api_key_id")
    if api_key_id is None:
        return
    try:
        await enforce_rate_limit(
            state["store"],
            state["config"],
            api_key_id,
            state.get("rpm_limit"),
        )
    except HTTPException as exc:
        raise ToolError(str(exc.detail)) from exc


async def _acting_agent(agent_id: str | None) -> str:
    """Resolve the agent for this process, or raise ``ToolError``.

    A bound key that omits ``agent_id`` acts as its agent. A different id is
    rejected. Local mode and a tenant-admin key may name any agent; an
    omission means ``default``. When a key is in use, the call counts toward
    that key's rate limit before the tool runs.
    """
    state = _get_state()
    api_key_id = state.get("api_key_id")
    if api_key_id is not None:
        try:
            await enforce_rate_limit(
                state["store"],
                state["config"],
                api_key_id,
                state.get("rpm_limit"),
            )
        except HTTPException as exc:
            raise ToolError(str(exc.detail)) from exc
    try:
        return resolve_agent_id(agent_id, state.get("bound_agent_id"))
    except AgentBindingError as exc:
        raise ToolError(str(exc)) from exc
    except HTTPException as exc:
        raise ToolError(str(exc.detail)) from exc


def _build_mcp() -> FastMCP:
    """Build the stdio MCP server.

    Tools are thin wrappers over the shared implementations in ``tool_impls.py``
    (the same ones the HTTP transport uses). The tenant, API key, and bound
    agent come from the state set in ``_run``.
    """
    mcp = FastMCP("pesto-memory")

    @mcp.tool()
    async def add_memory(
        content: str,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        session_id: str | None = None,
        provenance: dict | None = None,
        topic_slug: str | None = None,
    ) -> str:
        """Store a memory.

        Args:
            content: The memory text to store.
            agent_id: Acting agent. Omit it to use the key's agent, or
                "default" when the process is a tenant-admin key or local mode.
            namespace_id: Optional namespace UUID (requires write access).
            session_id: Optional session/conversation id, recorded on the
                audit trail to correlate this call with related calls. Never
                affects results.
            provenance: Optional epistemic provenance — how this memory came
                to be believed. Keys: source_type (observed|told|sensor|
                inferred|derived|imported), source_id, confidence (0.0–1.0),
                evidence_count (>=1), verified (bool).
            topic_slug: Optional existing topic in namespace_id to attach
                this memory to.
        """
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await add_memory_impl(
            state["store"],
            state["pool"],
            state["tenant_id"],
            state.get("api_key_id"),
            content,
            agent_id,
            namespace_id,
            session_id,
            provenance,
            topic_slug,
        )

    @mcp.tool()
    async def search_memory(
        query: str,
        top_k: int = 5,
        agent_id: str | None = None,
        namespace_id: str | None = None,
        session_id: str | None = None,
        include_attribution: bool = False,
        include_provenance: bool = False,
    ) -> list[str]:
        """Search memories.

        Args:
            query: Natural language search query.
            top_k: Number of results to return (default 5).
            agent_id: Acting agent. Omit it to use the key's agent, or
                "default" when the process is a tenant-admin key or local mode.
            namespace_id: Optional namespace UUID (requires read access).
            session_id: Optional session/conversation id, recorded on the
                audit trail to correlate this call with related calls. Never
                affects results.
            include_attribution: When true, prefix each result with the
                authoring agent ("[from <agent>] ...").
            include_provenance: When true, prefix each result with its
                epistemic claim ("[source=sensor confidence=0.85] ...");
                results with no claim get no prefix.
        """
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await search_memory_impl(
            state["store"],
            state["pool"],
            state["tenant_id"],
            state.get("api_key_id"),
            query,
            top_k,
            agent_id,
            namespace_id,
            session_id,
            include_attribution,
            include_provenance,
        )

    @mcp.tool()
    async def create_namespace(
        name: str,
        read_policy: str = "grant",
        write_policy: str = "grant",
    ) -> dict:
        """Create a namespace. Requires a tenant-admin key.

        Args:
            name: Namespace name, unique for this tenant.
            read_policy: ``grant`` or ``open``. Default ``grant``.
            write_policy: ``grant`` or ``open``. Default ``grant``.
        """
        await _charge_stdio_key()
        state = _get_state()
        return await create_namespace_impl(
            state["store"],
            state["tenant_id"],
            state.get("api_key_id"),
            name,
            read_policy,
            write_policy,
            admin=state.get("bound_agent_id") is None,
        )

    @mcp.tool()
    async def list_namespaces() -> dict:
        """List namespaces for this tenant."""
        await _charge_stdio_key()
        state = _get_state()
        return await list_namespaces_impl(
            state["store"],
            state["tenant_id"],
            state.get("api_key_id"),
        )

    @mcp.tool()
    async def add_documents(
        documents: list[str],
        agent_id: str | None = None,
        namespace_id: str | None = None,
        session_id: str | None = None,
        provenance: dict | None = None,
    ) -> str:
        """Store a batch of documents (already-extracted text).

        Each document is recursively decomposed into atomic memories in the
        background (ADR-009).

        Args:
            documents: Document texts to ingest (at least one; capped per call).
            agent_id: Acting agent. Omit it to use the key's agent, or
                "default" when the process is a tenant-admin key or local mode.
            namespace_id: Optional namespace UUID (requires write access).
            session_id: Optional session/conversation id, recorded on the
                audit trail to correlate this call with related calls. Never
                affects results.
            provenance: Optional document-level epistemic provenance (same
                keys as add_memory); applies to every persisted leaf.
        """
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await add_documents_impl(
            state["store"],
            state["pool"],
            state["tenant_id"],
            state.get("api_key_id"),
            documents,
            agent_id,
            namespace_id,
            session_id,
            provenance,
        )

    @mcp.tool()
    async def add_memories_batch(
        contents: list[str],
        agent_id: str | None = None,
        namespace_id: str | None = None,
        session_id: str | None = None,
        provenance: dict | None = None,
        topic_slug: str | None = None,
    ) -> str:
        """Store a batch of memories.

        Args:
            contents: Memory texts to store (at least one; capped per call).
            agent_id: Acting agent. Omit it to use the key's agent, or
                "default" when the process is a tenant-admin key or local mode.
            namespace_id: Optional namespace UUID (requires write access).
            session_id: Optional session/conversation id, recorded on the
                audit trail to correlate this call with related calls. Never
                affects results.
            provenance: Optional epistemic provenance (same keys as
                add_memory); applies to every memory in the batch.
        """
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await add_memories_batch_impl(
            state["store"],
            state["pool"],
            state["tenant_id"],
            state.get("api_key_id"),
            contents,
            agent_id,
            namespace_id,
            session_id,
            provenance,
            topic_slug,
        )

    @mcp.tool()
    async def dream(
        agent_id: str | None = None,
        namespace_id: str | None = None,
        session_id: str | None = None,
    ) -> dict:
        """Run one memory consolidation + forgetting pass (ADR-015).

        Consolidates aging, associated memories into gists (archiving originals
        only behind a replay-validation gate) and discovers associative links.

        Args:
            agent_id: Acting agent. Omit it to use the key's agent, or
                "default" when the process is a tenant-admin key or local mode.
            namespace_id: Optional namespace UUID (requires write access).
            session_id: Optional session/conversation id, recorded on the
                audit trail to correlate this call with related calls. Never
                affects results.
        """
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await dream_impl(
            state["store"],
            state["pool"],
            state["tenant_id"],
            state.get("api_key_id"),
            agent_id,
            namespace_id,
            session_id,
        )

    @mcp.tool()
    async def create_topic(
        namespace_id: str,
        slug: str,
        agent_id: str | None = None,
        title: str | None = None,
        pinned: bool = False,
        allow_dream_overwrite: bool = False,
    ) -> dict:
        """Create a named topic in a namespace. Requires write access.

        allow_dream_overwrite lets dream replace a pinned or manually set
        gist. The default false still allows the first gist and later
        replacements of a gist dream itself wrote, unless the topic is pinned.
        """
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            create_topic_impl(
                state["store"],
                state["tenant_id"],
                agent_id,
                namespace_id,
                slug,
                title=title,
                pinned=pinned,
                allow_dream_overwrite=allow_dream_overwrite,
            )
        )

    @mcp.tool()
    async def rename_topic(
        namespace_id: str,
        slug: str,
        new_slug: str,
        agent_id: str | None = None,
    ) -> dict:
        """Rename a topic. The gist, revision, and attached memories stay."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            update_topic_impl(
                state["store"],
                state["tenant_id"],
                agent_id,
                namespace_id,
                slug,
                new_slug=new_slug,
            )
        )

    @mcp.tool()
    async def set_topic_dream_policy(
        namespace_id: str,
        slug: str,
        allow_dream_overwrite: bool,
        agent_id: str | None = None,
    ) -> dict:
        """Choose whether dream may replace this topic's pinned or manual gist."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            update_topic_impl(
                state["store"],
                state["tenant_id"],
                agent_id,
                namespace_id,
                slug,
                allow_dream_overwrite=allow_dream_overwrite,
                update_allow_dream_overwrite=True,
            )
        )

    @mcp.tool()
    async def set_topic_gist(
        namespace_id: str,
        slug: str,
        gist: str,
        expected_revision: int,
        agent_id: str | None = None,
    ) -> dict:
        """Set the current gist if gist_revision still matches. No LLM call.

        The gist text is embedded so ordinary search can surface the page.
        This marks the gist as manual: dream will not replace it unless the
        topic opted in with allow_dream_overwrite.
        """
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            set_topic_gist_impl(
                state["store"],
                state["tenant_id"],
                agent_id,
                namespace_id,
                slug,
                gist,
                expected_revision,
                embedder=state["pool"].get(state["tenant_id"], agent_id).embedder,
            )
        )

    @mcp.tool()
    async def rebuild_topic_gist(
        namespace_id: str,
        slug: str,
        agent_id: str | None = None,
    ) -> dict:
        """Rebuild one topic's gist from its attached memories.

        One worker at a time. Publishes through the same compare-and-swap as
        set_topic_gist. A pinned or manually set gist is kept unless the
        topic opted in. Invalid model output keeps the current gist.
        """
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            rebuild_topic_gist_impl(
                state["store"],
                state["pool"],
                state["tenant_id"],
                agent_id,
                namespace_id,
                slug,
            )
        )

    @mcp.tool()
    async def get_topic(
        namespace_id: str, slug: str, agent_id: str | None = None
    ) -> dict:
        """Current gist plus evidence. Exact lookup, no LLM call."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            get_topic_impl(
                state["store"], state["tenant_id"], agent_id, namespace_id, slug
            )
        )

    @mcp.tool()
    async def list_topics(namespace_id: str, agent_id: str | None = None) -> dict:
        """List topic slugs in a namespace, ordered by slug."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            list_topics_impl(state["store"], state["tenant_id"], agent_id, namespace_id)
        )

    @mcp.tool()
    async def pin_memory(action_id: int, agent_id: str | None = None) -> dict:
        """Pin a memory so decay, archival, dream, and the janitor leave it alone."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            set_memory_pinned_impl(
                state["store"], state["tenant_id"], agent_id, action_id, True
            )
        )

    @mcp.tool()
    async def unpin_memory(action_id: int, agent_id: str | None = None) -> dict:
        """Clear a memory pin. Forgetting applies to it again."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            set_memory_pinned_impl(
                state["store"], state["tenant_id"], agent_id, action_id, False
            )
        )

    @mcp.tool()
    async def pin_topic(
        namespace_id: str, slug: str, agent_id: str | None = None
    ) -> dict:
        """Pin a topic so its current gist is protected from forgetting."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            set_topic_pinned_impl(
                state["store"], state["tenant_id"], agent_id, namespace_id, slug, True
            )
        )

    @mcp.tool()
    async def unpin_topic(
        namespace_id: str, slug: str, agent_id: str | None = None
    ) -> dict:
        """Unpin a topic. A gist memory's own pin still applies."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            set_topic_pinned_impl(
                state["store"], state["tenant_id"], agent_id, namespace_id, slug, False
            )
        )

    @mcp.tool()
    async def add_relation(
        from_action_id: int,
        to_action_id: int,
        relation_type: str,
        agent_id: str | None = None,
    ) -> dict:
        """Record a typed link: 'supersedes' or 'contradicts'."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            add_relation_impl(
                state["store"],
                state["tenant_id"],
                agent_id,
                from_action_id,
                to_action_id,
                relation_type,
            )
        )

    def _admin() -> bool:
        return _get_state().get("bound_agent_id") is None

    @mcp.tool()
    async def get_memory_receipt(
        memory_id: int, agent_id: str | None = None
    ) -> dict:
        """Why a memory exists: writer, key, session, replacements, and reasons."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            memory_receipt_impl(
                state["store"],
                state["tenant_id"],
                agent_id,
                memory_id,
                admin=_admin(),
            )
        )

    @mcp.tool()
    async def restore_memory(
        memory_id: int, reason: str, agent_id: str | None = None
    ) -> dict:
        """Make an archived memory active again. Records the reason."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            restore_memory_impl(
                state["store"],
                state["tenant_id"],
                agent_id,
                memory_id,
                reason,
                admin=_admin(),
                actor_key_id=state.get("api_key_id"),
            )
        )

    @mcp.tool()
    async def undelete_memory(
        memory_id: int, reason: str, agent_id: str | None = None
    ) -> dict:
        """Undo a soft delete. An archived memory stays archived."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            undelete_memory_impl(
                state["store"],
                state["tenant_id"],
                agent_id,
                memory_id,
                reason,
                admin=_admin(),
                actor_key_id=state.get("api_key_id"),
            )
        )

    @mcp.tool()
    async def undo_supersede(
        newer_id: int,
        older_id: int,
        reason: str,
        agent_id: str | None = None,
    ) -> dict:
        """Reverse a supersede. The older note becomes active. The newer stays."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            undo_supersede_impl(
                state["store"],
                state["tenant_id"],
                agent_id,
                newer_id,
                older_id,
                reason,
                admin=_admin(),
                actor_key_id=state.get("api_key_id"),
            )
        )

    @mcp.tool()
    async def purge_memory(
        memory_id: int, reason: str, agent_id: str | None = None
    ) -> dict:
        """Hard-delete a memory. The receipt keeps the text and the reason."""
        state = _get_state()
        agent_id = await _acting_agent(agent_id)
        return await _topic_call(
            purge_memory_impl(
                state["store"],
                state["tenant_id"],
                agent_id,
                memory_id,
                reason,
                admin=_admin(),
                actor_key_id=state.get("api_key_id"),
            )
        )

    return mcp


_state: dict | None = None


def _get_state() -> dict:
    if _state is None:
        raise RuntimeError("State not initialized")
    return _state


async def _run() -> None:
    """Keep database connections, workers, and transport on one event loop."""
    global _state
    try:
        auth_config = stdio_auth_from_env()
    except StdioAuthError as exc:
        _stdio_auth_failure(exc)
    state = await build_production_state()
    try:
        try:
            identity = await authenticate_stdio(state.store, auth_config)
        except StdioAuthError as exc:
            _stdio_auth_failure(exc)
        _state = {
            "store": state.store,
            "pool": state.pool,
            "config": state.config,
            "tenant_id": identity.tenant_id,
            "api_key_id": identity.api_key_id,
            "bound_agent_id": identity.bound_agent_id,
            "rpm_limit": identity.rpm_limit,
        }
        await _build_mcp().run_async(transport="stdio")
    finally:
        try:
            await state.pool.aclose()
        finally:
            try:
                await state.store.close()
            finally:
                _state = None


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
