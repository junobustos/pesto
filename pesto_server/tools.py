"""FastMCP tool definitions for the HTTP ``/mcp`` transport.

These are thin wrappers: each resolves the caller's tenant/API key from the
ContextVars set by the auth middleware, then delegates to the transport-agnostic
implementation in ``tool_impls.py`` (shared with the stdio transport so the two
never drift).
"""

from __future__ import annotations

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from pesto_core.long_term.topics import TopicError

from .auth import (
    AgentBindingError,
    get_bound_agent_id,
    get_current_api_key_id,
    get_current_tenant_id,
    resolve_agent_id,
)
from .state import get_app_state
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


def _topic_call(awaitable):
    """Await a topic impl and turn TopicError into ToolError."""

    async def _run():
        try:
            return await awaitable
        except TopicError as exc:
            raise ToolError(topic_error_text(exc)) from exc

    return _run()


def _bound_agent(agent_id: str | None) -> str:
    """Resolve the acting agent for an HTTP MCP call, or raise ToolError.

    The HTTP middleware already returns 403 for a mismatched JSON-RPC
    ``agent_id``. This is the same check inside the tool so a call cannot
    proceed as another agent if that screen is skipped.
    """
    try:
        return resolve_agent_id(agent_id, get_bound_agent_id())
    except AgentBindingError as exc:
        raise ToolError(str(exc)) from exc


def create_mcp() -> FastMCP:
    """Build a fresh FastMCP instance with tool definitions."""
    mcp = FastMCP("pesto-memory")

    @mcp.tool()
    async def add_memory(
        content: str,
        agent_id: str = "default",
        namespace_id: str | None = None,
        session_id: str | None = None,
        provenance: dict | None = None,
        topic_slug: str | None = None,
    ) -> str:
        """Store a memory for the authenticated tenant.

        Args:
            content: The memory text to store.
            agent_id: Agent identifier. A tenant-admin key defaults to
                "default" and may name any agent. A key bound to an agent may
                only use that agent; omit the argument to act as the bound
                agent. A different id is rejected.
            namespace_id: Optional namespace UUID. The agent needs write access
                (a can_write grant, or the namespace's write_policy is "open").
            session_id: Optional session/conversation id, recorded on the
                audit trail to correlate this call with related calls. Never
                affects results.
            provenance: Optional epistemic provenance — how this memory came
                to be believed. Keys: source_type (observed|told|sensor|
                inferred|derived|imported), source_id (sensor/user/doc ref),
                confidence (0.0–1.0), evidence_count (>=1 corroborating
                observations), verified (bool). Confidence nudges retrieval
                ranking (bounded); omitted provenance is neutral.
            topic_slug: Optional topic address in namespace_id. The memory
                is attached to that topic by the inbox worker. The topic
                must already exist.

        Returns:
            Confirmation message, or an error string if the agent lacks access
            or the provenance payload is invalid.
        """
        state = get_app_state()
        return await add_memory_impl(
            state.store,
            state.pool,
            get_current_tenant_id(),
            get_current_api_key_id(),
            content,
            _bound_agent(agent_id),
            namespace_id,
            session_id,
            provenance,
            topic_slug,
        )

    @mcp.tool()
    async def search_memory(
        query: str,
        top_k: int = 5,
        agent_id: str = "default",
        namespace_id: str | None = None,
        session_id: str | None = None,
        include_attribution: bool = False,
        include_provenance: bool = False,
    ) -> list[str]:
        """Search memories for the authenticated tenant.

        Args:
            query: Natural language search query.
            top_k: Number of results to return (default 5).
            agent_id: Agent identifier. A tenant-admin key defaults to
                "default" and may name any agent. A bound key may only use
                its agent (omit the argument to do so).
            namespace_id: Optional namespace UUID to search across all member
                agents. The agent needs read access (a can_read grant, or the
                namespace's read_policy is "open").
            session_id: Optional session/conversation id, recorded on the
                audit trail to correlate this call with related calls. Never
                affects results.

            include_attribution: When true, prefix each result with the
                authoring agent ("[from <agent>] ...") — useful in shared
                namespaces to see whose knowledge answered.
            include_provenance: When true, prefix each result with its
                epistemic claim ("[source=sensor confidence=0.85] ...") so
                the caller can weigh trust; results with no claim get no
                prefix.

        Returns:
            List of matching memory texts. Raises a tool error if the agent
            lacks read access to the namespace.
        """
        state = get_app_state()
        return await search_memory_impl(
            state.store,
            state.pool,
            get_current_tenant_id(),
            get_current_api_key_id(),
            query,
            top_k,
            _bound_agent(agent_id),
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

        Returns:
            The created namespace, including ``namespace_id``.
        """
        state = get_app_state()
        return await create_namespace_impl(
            state.store,
            get_current_tenant_id(),
            get_current_api_key_id(),
            name,
            read_policy,
            write_policy,
            admin=get_bound_agent_id() is None,
        )

    @mcp.tool()
    async def list_namespaces() -> dict:
        """List namespaces for the authenticated tenant.

        Returns:
            ``{"namespaces": [...]}`` with each namespace id, name, and policy.
        """
        state = get_app_state()
        return await list_namespaces_impl(
            state.store,
            get_current_tenant_id(),
            get_current_api_key_id(),
        )

    @mcp.tool()
    async def add_documents(
        documents: list[str],
        agent_id: str = "default",
        namespace_id: str | None = None,
        session_id: str | None = None,
        provenance: dict | None = None,
    ) -> str:
        """Store a batch of documents for the authenticated tenant.

        Each document is recursively decomposed into atomic memories in the
        background (ADR-009). Pass already-extracted text — parsing of file bytes
        (PDF/DOCX/…) is not done here.

        Args:
            documents: Document texts to ingest (at least one; capped per call).
            agent_id: Agent identifier. A tenant-admin key defaults to
                "default" and may name any agent. A bound key may only use
                its agent (omit the argument to do so).
            namespace_id: Optional namespace UUID. The agent needs write access
                (a can_write grant, or the namespace's write_policy is "open").
                Checked once for the whole batch.
            session_id: Optional session/conversation id, recorded on the
                audit trail to correlate this call with related calls. Never
                affects results.
            provenance: Optional document-level epistemic provenance (same
                keys as add_memory); applies to every persisted leaf of every
                document in the batch.

        Returns:
            Confirmation message, or an error string on invalid input or if the
            agent lacks write access.
        """
        state = get_app_state()
        return await add_documents_impl(
            state.store,
            state.pool,
            get_current_tenant_id(),
            get_current_api_key_id(),
            documents,
            _bound_agent(agent_id),
            namespace_id,
            session_id,
            provenance,
        )

    @mcp.tool()
    async def add_memories_batch(
        contents: list[str],
        agent_id: str = "default",
        namespace_id: str | None = None,
        session_id: str | None = None,
        provenance: dict | None = None,
        topic_slug: str | None = None,
    ) -> str:
        """Store a batch of memories for the authenticated tenant.

        Enqueue order is persist order; decomposition runs in the background.

        Args:
            contents: Memory texts to store (at least one; capped per call).
            agent_id: Agent identifier. A tenant-admin key defaults to
                "default" and may name any agent. A bound key may only use
                its agent (omit the argument to do so).
            namespace_id: Optional namespace UUID. The agent needs write access
                (a can_write grant, or the namespace's write_policy is "open").
                Checked once for the whole batch.
            session_id: Optional session/conversation id, recorded on the
                audit trail to correlate this call with related calls. Never
                affects results.
            provenance: Optional epistemic provenance (same keys as
                add_memory); applies to every memory in the batch.
            topic_slug: Optional topic address in namespace_id. Every memory
                in the batch is attached to that existing topic.

        Returns:
            Confirmation message, or an error string on invalid input or if the
            agent lacks write access.
        """
        state = get_app_state()
        return await add_memories_batch_impl(
            state.store,
            state.pool,
            get_current_tenant_id(),
            get_current_api_key_id(),
            contents,
            _bound_agent(agent_id),
            namespace_id,
            session_id,
            provenance,
            topic_slug,
        )

    @mcp.tool()
    async def dream(
        agent_id: str = "default",
        namespace_id: str | None = None,
        session_id: str | None = None,
    ) -> dict:
        """Run one memory consolidation + forgetting pass (ADR-015).

        Consolidates clusters of aging, associated memories into gists (archiving
        the originals only after a replay-validation gate confirms the gist still
        answers their past queries) and discovers new associative links. Intended
        as an idle-time / maintenance operation.

        Args:
            agent_id: Agent whose private memories to consolidate. A
                tenant-admin key defaults to "default" and may name any
                agent. A bound key may only use its agent (omit the argument
                to do so). Ignored for the memory scope when namespace_id is set.
            namespace_id: Optional namespace UUID to consolidate instead of the
                agent's private space; requires write access.
            session_id: Optional session/conversation id, recorded on the
                audit trail to correlate this call with related calls. Never
                affects results.

        Returns:
            A report dict (gists_created, memories_demoted, links_added, ...),
            or {"error": ...} if the agent lacks write access to the namespace.
        """
        state = get_app_state()
        return await dream_impl(
            state.store,
            state.pool,
            get_current_tenant_id(),
            get_current_api_key_id(),
            _bound_agent(agent_id),
            namespace_id,
            session_id,
        )

    @mcp.tool()
    async def create_topic(
        namespace_id: str,
        slug: str,
        agent_id: str = "default",
        title: str | None = None,
        pinned: bool = False,
        allow_dream_overwrite: bool = False,
    ) -> dict:
        """Create a named topic in a namespace. Requires write access.

        A topic is a stable address (slug), for example "rover" or
        "entities/rover". It does not replace memories; agents attach
        memories to it with add_memory's topic_slug.

        allow_dream_overwrite: when false (the default), dream may write
            the first gist and may replace a gist it previously wrote on
            an unpinned topic, but it will not replace a pinned topic's
            gist or a gist set with set_topic_gist.
        """
        state = get_app_state()
        return await _topic_call(
            create_topic_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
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
        agent_id: str = "default",
    ) -> dict:
        """Rename a topic. The gist, revision, and attached memories stay."""
        state = get_app_state()
        return await _topic_call(
            update_topic_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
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
        agent_id: str = "default",
    ) -> dict:
        """Choose whether dream may replace this topic's pinned or manual gist.

        The default is false: dream still writes the first gist, and still
        replaces a gist that dream itself published, unless the topic is
        pinned. True lets dream replace a pinned topic's gist and a gist
        written with set_topic_gist. Requires write access.
        """
        state = get_app_state()
        return await _topic_call(
            update_topic_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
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
        agent_id: str = "default",
    ) -> dict:
        """Set the topic's current summary if gist_revision still matches.

        expected_revision is 0 for the first gist. A mismatch raises an
        error and writes nothing. The previous summary is kept and marked
        superseded; source memories are not deleted. No LLM is called.
        """
        state = get_app_state()
        acting = _bound_agent(agent_id)
        return await _topic_call(
            set_topic_gist_impl(
                state.store,
                get_current_tenant_id(),
                acting,
                namespace_id,
                slug,
                gist,
                expected_revision,
                embedder=state.pool.get(get_current_tenant_id(), acting).embedder,
            )
        )

    @mcp.tool()
    async def rebuild_topic_gist(
        namespace_id: str,
        slug: str,
        agent_id: str = "default",
    ) -> dict:
        """Rebuild one topic's gist from its attached memories.

        Takes a per-topic lease so only one worker rebuilds it. The new gist
        is published with the same compare-and-swap as set_topic_gist. A
        manual edit that lands first stays current. A pinned topic, or a gist
        set manually, is not replaced unless the topic opted in with
        allow_dream_overwrite. Invalid model output keeps the current gist.
        Returns status busy when another worker already holds the lease.
        Requires write access.
        """
        state = get_app_state()
        return await _topic_call(
            rebuild_topic_gist_impl(
                state.store,
                state.pool,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                namespace_id,
                slug,
            )
        )

    @mcp.tool()
    async def get_topic(
        namespace_id: str,
        slug: str,
        agent_id: str = "default",
    ) -> dict:
        """Return the current gist and its evidence for this slug.

        Exact lookup. Does not call an LLM or rank by similarity. Evidence
        includes provenance and notes memories that are superseded or
        contradicted. Old gist versions are listed and are never deleted
        by an update.
        """
        state = get_app_state()
        return await _topic_call(
            get_topic_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                namespace_id,
                slug,
            )
        )

    @mcp.tool()
    async def list_topics(
        namespace_id: str,
        agent_id: str = "default",
    ) -> dict:
        """List topic slugs in a namespace, ordered by slug. Requires read access."""
        state = get_app_state()
        return await _topic_call(
            list_topics_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                namespace_id,
            )
        )

    @mcp.tool()
    async def pin_memory(action_id: int, agent_id: str = "default") -> dict:
        """Pin a memory so decay, archival, dream, and the janitor leave it alone."""
        state = get_app_state()
        return await _topic_call(
            set_memory_pinned_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                action_id,
                True,
            )
        )

    @mcp.tool()
    async def unpin_memory(action_id: int, agent_id: str = "default") -> dict:
        """Clear a memory pin. Forgetting applies to it again."""
        state = get_app_state()
        return await _topic_call(
            set_memory_pinned_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                action_id,
                False,
            )
        )

    @mcp.tool()
    async def pin_topic(
        namespace_id: str,
        slug: str,
        agent_id: str = "default",
    ) -> dict:
        """Pin a topic. Its current gist stays protected if that memory is unpinned."""
        state = get_app_state()
        return await _topic_call(
            set_topic_pinned_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                namespace_id,
                slug,
                True,
            )
        )

    @mcp.tool()
    async def unpin_topic(
        namespace_id: str,
        slug: str,
        agent_id: str = "default",
    ) -> dict:
        """Unpin a topic. The gist memory's own pin, if any, still applies."""
        state = get_app_state()
        return await _topic_call(
            set_topic_pinned_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                namespace_id,
                slug,
                False,
            )
        )

    @mcp.tool()
    async def add_relation(
        from_action_id: int,
        to_action_id: int,
        relation_type: str,
        agent_id: str = "default",
    ) -> dict:
        """Record a typed link: 'supersedes' or 'contradicts'.

        `from` supersedes `to`. Untyped action_links are unchanged.
        Both memories must be in the same namespace (or both private to
        this agent). Requires write access.
        """
        state = get_app_state()
        return await _topic_call(
            add_relation_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                from_action_id,
                to_action_id,
                relation_type,
            )
        )

    @mcp.tool()
    async def get_memory_receipt(memory_id: int, agent_id: str = "default") -> dict:
        """Why a memory exists: who wrote it, from where, and what changed it.

        Includes the original text, the key label, the session, what this
        note replaced, what replaced it, and the reason on each change.
        """
        state = get_app_state()
        return await _topic_call(
            memory_receipt_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                memory_id,
                admin=get_bound_agent_id() is None,
            )
        )

    @mcp.tool()
    async def restore_memory(
        memory_id: int, reason: str, agent_id: str = "default"
    ) -> dict:
        """Make an archived memory active again. Records the reason."""
        state = get_app_state()
        return await _topic_call(
            restore_memory_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                memory_id,
                reason,
                admin=get_bound_agent_id() is None,
                actor_key_id=get_current_api_key_id(),
            )
        )

    @mcp.tool()
    async def undelete_memory(
        memory_id: int, reason: str, agent_id: str = "default"
    ) -> dict:
        """Undo a soft delete. An archived memory stays archived."""
        state = get_app_state()
        return await _topic_call(
            undelete_memory_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                memory_id,
                reason,
                admin=get_bound_agent_id() is None,
                actor_key_id=get_current_api_key_id(),
            )
        )

    @mcp.tool()
    async def undo_supersede(
        newer_id: int, older_id: int, reason: str, agent_id: str = "default"
    ) -> dict:
        """Reverse a supersede. The older note becomes active. The newer stays."""
        state = get_app_state()
        return await _topic_call(
            undo_supersede_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                newer_id,
                older_id,
                reason,
                admin=get_bound_agent_id() is None,
                actor_key_id=get_current_api_key_id(),
            )
        )

    @mcp.tool()
    async def purge_memory(
        memory_id: int, reason: str, agent_id: str = "default"
    ) -> dict:
        """Hard-delete a memory. Tenant-admin key. The receipt drops the text."""
        state = get_app_state()
        return await _topic_call(
            purge_memory_impl(
                state.store,
                get_current_tenant_id(),
                _bound_agent(agent_id),
                memory_id,
                reason,
                admin=get_bound_agent_id() is None,
                actor_key_id=get_current_api_key_id(),
            )
        )

    return mcp
