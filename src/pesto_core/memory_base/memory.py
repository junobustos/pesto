from typing import TYPE_CHECKING, Sequence

from ..embed import Embedder, LocalEmbedder
from ..encoding import Encoder
from ..long_term import LongTermMemory
from ..reference_frame import ReferenceFrame
from ..short_term import ShortTermMemory
from .schemas import Memory, MemoryProvenance

if TYPE_CHECKING:
    from ..document.decompose import SplitResult


class MemoryBase:
    def __init__(
        self,
        embedder: Embedder | None = None,
        *,
        store=None,
        tenant_id: str = "default",
        agent_id: str = "default",
        llm_client=None,
        stm_rf_concurrency: int = 6,
        stm_recent_maxlen: int = 50,
    ):
        self.embedder = embedder if embedder is not None else LocalEmbedder()
        self._llm_client = llm_client
        self.encoder = Encoder()
        self.long_term_memory = LongTermMemory(
            store=store,
            tenant_id=tenant_id,
            agent_id=agent_id,
            llm_client=llm_client,
        )
        self.short_term_memory = ShortTermMemory(
            self.encoder,
            self.long_term_memory,
            self.embedder,
            rf_generator=self._generate_rf,
            splitter=self._split_document_node,
            rf_concurrency=stm_rf_concurrency,
            recent_maxlen=stm_recent_maxlen,
        )

    async def _generate_rf(self, action: str) -> ReferenceFrame:
        from ..reference_frame import generate_reference_frame

        return await generate_reference_frame(action, llm_client=self._llm_client)

    async def _split_document_node(
        self,
        content: str,
        parent_rf: ReferenceFrame | None,
        parent_gist: str | None,
    ) -> "SplitResult":
        from ..document.splitter import llm_split

        return await llm_split(
            content, parent_rf, parent_gist, llm_client=self._llm_client
        )

    async def add(
        self,
        action: str | Memory,
        reference_frame: ReferenceFrame | None = None,
        *,
        namespace_id: str | None = None,
        session_id: str | None = None,
        source: str | None = None,
        provenance: MemoryProvenance | None = None,
        topic_id: int | None = None,
        api_key_id: int | None = None,
    ) -> None:
        """Fast-ack add: returns once the memory is accepted into the
        short-term queue. Reference-frame generation (when omitted) and
        persistence happen in the background — call ``flush()`` for
        read-your-writes. Pass a Memory, or action + reference_frame.
        ``session_id``/``source`` ride to the worker for the add_events
        audit row (LIT-039). ``provenance`` (ADR-017) is the caller's
        epistemic claim — how this memory came to be believed; distinct
        from ``source`` (the ingest channel). When a Memory object carrying
        its own provenance is passed, the keyword wins.
        """
        if isinstance(action, Memory):
            if reference_frame is not None:
                raise ValueError("When passing a Memory, do not pass reference_frame")
            text = action.action
            rf = action.reference_frame
            if provenance is None:
                provenance = action.provenance
        else:
            text = action
            rf = reference_frame
        await self.short_term_memory.add(
            text,
            rf,
            namespace_id=namespace_id,
            session_id=session_id,
            source=source,
            provenance=provenance,
            topic_id=topic_id,
            api_key_id=api_key_id,
        )

    async def add_document(
        self,
        text: str,
        *,
        namespace_id: str | None = None,
        session_id: str | None = None,
        source: str | None = None,
        provenance: MemoryProvenance | None = None,
        api_key_id: int | None = None,
    ) -> None:
        """Fast-ack ingest of a whole document (ADR-009).

        The extracted text is enqueued as a durable document work item and
        recursively decomposed into atomic, context-enriched memories in the
        background. Parsing (file bytes → text) happens at the caller/edge;
        this takes already-extracted text. Call ``flush()`` for
        read-your-writes. Requires a persistent store. ``session_id``/
        ``source`` propagate to every persisted leaf's audit row (LIT-039);
        document-level ``provenance`` (ADR-017) applies to every persisted
        leaf the same way."""
        await self.short_term_memory.add_document(
            text,
            namespace_id=namespace_id,
            session_id=session_id,
            source=source,
            provenance=provenance,
            api_key_id=api_key_id,
        )

    async def add_many(
        self,
        contents: Sequence[str],
        *,
        namespace_id: str | None = None,
        session_id: str | None = None,
        source: str | None = None,
        provenance: MemoryProvenance | None = None,
        topic_id: int | None = None,
        api_key_id: int | None = None,
    ) -> int:
        """Queue a batch of memories. Enqueue order is persist order;
        decomposition runs in parallel in the background. Returns the number
        queued. ``provenance`` (ADR-017) applies to every memory in the
        batch."""
        for content in contents:
            await self.short_term_memory.add(
                content,
                namespace_id=namespace_id,
                session_id=session_id,
                source=source,
                provenance=provenance,
                topic_id=topic_id,
                api_key_id=api_key_id,
            )
        return len(contents)

    async def dream(
        self,
        *,
        namespace_id: str | None = None,
        config=None,
        _reservation=None,
        _prestarted: bool = False,
    ) -> dict:
        """Run one consolidation + forgetting pass (ADR-015 Phase 2).

        NREM consolidates clusters of aging, associated memories into gists and
        soft-archives the sources once a replay-validation gate confirms the
        gist still answers their historical queries; REM discovers links between
        two-hop-related memories. Scope: this instance's agent by default, or a
        namespace when ``namespace_id`` is given. Requires a persistent store —
        raises in no-store mode. Returns the pass report as a dict.
        """
        from ..long_term.consolidation.gate import owns, release, reserve

        reservation = _reservation
        if _prestarted and reservation is None:
            raise RuntimeError("A prestarted dream requires its reservation")
        if reservation is None:
            reservation, active = reserve(self.long_term_memory.tenant_id)
            if reservation is None:
                return {
                    "skipped": "another dream pass is running in this process",
                    "running_run_id": (
                        active.run_id
                        if active.tenant_id == self.long_term_memory.tenant_id
                        else None
                    ),
                }
        elif (
            not owns(reservation)
            or reservation.tenant_id != self.long_term_memory.tenant_id
        ):
            raise RuntimeError("Invalid dream reservation")
        try:
            return await self._dream_reserved(
                namespace_id=namespace_id,
                config=config,
                run_id=reservation.run_id,
                prestarted=_prestarted,
            )
        finally:
            release(reservation)

    async def _dream_reserved(
        self, *, namespace_id: str | None, config, run_id: str, prestarted: bool
    ) -> dict:
        ltm = self.long_term_memory
        if ltm.store is None:
            raise RuntimeError("dream() requires a persistent store")
        if self._llm_client is None:
            # Fail BEFORE opening a dream_runs row: gist synthesis and REM
            # link judging are LLM steps. Direct library callers can omit
            # a client, but consolidation requires one.
            raise RuntimeError(
                "dream() requires an LLM client — pass llm_client=... "
                "with a configured local or optional hosted model"
            )

        from ..encoding.resolution import resolve_reference_frame
        from ..long_term.consolidation import Dreamer
        from ..long_term.consolidation.persist import store_gist

        scope_agent_id = None if namespace_id is not None else ltm.agent_id

        async def persist_gist(
            text, rf, salience, *, namespace_id, agent_id, provenance=None
        ):
            # The Memory is constructed HERE, not in long_term — imports flow
            # memory_base → encoding → long_term, never upstream (persist.py
            # docstring). Resolution runs here for the same reason: gist
            # values must snap to stored spellings exactly like encoder adds
            # (LIT-043), or exact-string linking never fires for the gist.
            # ``provenance`` arrives as the dreamer's dict (source_type
            # "derived" + combined evidence, ADR-017) and is validated into
            # the model here, at the layer that owns the schema.
            rf_dict = rf.to_dict() if hasattr(rf, "to_dict") else dict(rf or {})
            resolved = await resolve_reference_frame(
                rf_dict,
                ltm,
                self.embedder,
                namespace_id=namespace_id,
            )
            return await store_gist(
                ltm.store,
                self.embedder,
                ltm.tenant_id,
                Memory(
                    action=text,
                    reference_frame=resolved,
                    provenance=provenance,
                ),
                salience,
                agent_id=agent_id,
                namespace_id=namespace_id,
            )

        dreamer = Dreamer(
            ltm.store,
            self.embedder,
            self._llm_client,
            ltm.tenant_id,
            agent_id=scope_agent_id,
            namespace_id=namespace_id,
            rf_generator=self._generate_rf,
            persist_gist=persist_gist,
            config=config,
        )
        report = await dreamer.dream(run_id=run_id, prestarted=prestarted)
        data = report.as_dict()
        # Topic pages are namespace-scoped. A pass that did not run (the
        # scope lease was already held) leaves pending rebuilds for the
        # pass that owns the lease.
        if namespace_id is not None and not data.get("skipped"):
            from ..long_term.consolidation.topic_rebuild import TopicRebuilder
            from ..long_term.schema import DREAM_AGENT_SENTINEL

            rebuilder = TopicRebuilder(
                ltm.store,
                self.embedder,
                self._llm_client,
                ltm.tenant_id,
                agent_id=DREAM_AGENT_SENTINEL,
            )
            data["topic_rebuilds"] = await rebuilder.rebuild_pending(namespace_id)
        return data

    async def flush(self) -> None:
        """Wait until every previously accepted memory is persisted."""
        await self.short_term_memory.flush()

    async def aclose(self) -> None:
        """Drain the write pipeline and reject further adds. Idempotent."""
        await self.short_term_memory.aclose()

    def show_short_term_memory(self):
        self.short_term_memory.show()

    async def retrieve(
        self,
        query: str,
        top_k: int = 1,
        *,
        query_reference_frame: ReferenceFrame | dict | None = None,
        namespace_id: str | None = None,
        session_id: str | None = None,
    ) -> list[str]:
        """Top-k actions from LTM. Store: domain activation
        + voting. No store: in-memory retrieval. Pass
        query_reference_frame to skip LLM call. Pass namespace_id
        to query across all agents in a shared namespace (store path only).
        Pass session_id to correlate the query log with the client session
        (LIT-039)."""
        return await self.long_term_memory.retrieve(
            query,
            self.embedder,
            top_k=top_k,
            query_reference_frame=query_reference_frame,
            namespace_id=namespace_id,
            session_id=session_id,
        )

    async def retrieve_with_ids(
        self,
        query: str,
        top_k: int = 1,
        *,
        query_reference_frame: ReferenceFrame | dict | None = None,
        namespace_id: str | None = None,
        session_id: str | None = None,
        trace=None,
    ) -> list[dict]:
        """Top-k memories as [{"id": int, "text": str}, ...]. Store path only.
        Pass namespace_id to query across all agents in a shared namespace.
        Pass session_id to correlate the query log with the client session
        (LIT-039). Pass an ``activation_retrieval.RetrievalTrace`` as ``trace``
        to record the ranking pass (ADR-019) — observation only."""
        return await self.long_term_memory.retrieve_with_ids(
            query,
            self.embedder,
            top_k=top_k,
            query_reference_frame=query_reference_frame,
            namespace_id=namespace_id,
            session_id=session_id,
            trace=trace,
        )
