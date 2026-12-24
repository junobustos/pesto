"""Short-term memory: durable write pipeline between ingestion and LTM (ADR-008).

``add()`` fast-acks by committing a raw row to the durable ``memory_inbox``
queue (one cheap INSERT, no LLM/embedding) and returning. A background worker
claims rows in FIFO id order, generates the reference frame (parallel, bounded)
when one wasn't supplied, and persists them **strictly serially** — the store's
two-hop link scan runs inside each insert's transaction and the retrieval evals
rely on insertion-order action ids. Parallel decompose, serial persist.

Because the queue is durable, a crash no longer loses acked memories: on the
next worker start, rows orphaned in 'processing' are recovered, and 'pending'
rows are simply picked up. ``flush()`` drains for read-your-writes; ``aclose()``
drains and stops on shutdown.

No-store mode (in-memory NetworkX graph, used by graph-only tests)
has no inbox table, so ``add()`` encodes synchronously and flush/aclose are
no-ops — durability is moot without a backing store.

"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import TYPE_CHECKING, Awaitable, Callable

from loguru import logger

from ..document.decompose import DEFAULT_MAX_DEPTH, SplitResult, decompose_step
from ..document.fragments import looks_fragmentary
from ..long_term.stance import inferred_provenance
from ..memory_base.schemas import Memory, MemoryProvenance
from ..reference_frame.schemas import ReferenceFrame

if TYPE_CHECKING:
    from ..embed import Embedder
    from ..encoding import Encoder
    from ..long_term import LongTermMemory


def _provenance_for(text: str, provenance) -> MemoryProvenance | dict | None:
    """Keep a caller claim. Otherwise mark jokes, chat, and rumors."""
    if provenance is not None:
        return provenance
    inferred = inferred_provenance(text)
    return inferred


RFGenerator = Callable[[str], Awaitable[ReferenceFrame]]
# Decomposes one document node given (content, parent_rf, parent_gist);
# returns a SplitResult ([] children means atomic) — LIT-042.
Splitter = Callable[
    [str, "ReferenceFrame | None", "str | None"],
    Awaitable[SplitResult],
]


class ShortTermMemory:
    """Durable fast-ack write pipeline feeding the encoder.

    Dependencies are constructor state (long-lived singletons owned by
    MemoryBase). ``rf_generator`` is injected as a callable so this module
    never imports the LLM layer. The store / tenant / agent are read off
    ``long_term_memory``.
    """

    def __init__(
        self,
        encoder: "Encoder",
        long_term_memory: "LongTermMemory",
        embedder: "Embedder",
        *,
        rf_generator: RFGenerator | None = None,
        splitter: Splitter | None = None,
        max_doc_depth: int = DEFAULT_MAX_DEPTH,
        recent_maxlen: int = 50,
        rf_concurrency: int = 6,
        persist_attempts: int = 3,
        retry_backoff_base: float = 0.5,
        claim_batch_size: int = 32,
        stuck_timeout_seconds: float = 300.0,
    ) -> None:
        self._encoder = encoder
        self._long_term_memory = long_term_memory
        self._embedder = embedder
        self._rf_generator = rf_generator
        self._splitter = splitter
        self._max_doc_depth = max_doc_depth
        self._persist_attempts = persist_attempts
        self._retry_backoff_base = retry_backoff_base
        self._claim_batch_size = claim_batch_size
        self._stuck_timeout_seconds = stuck_timeout_seconds

        # The durable backing queue and this base's scope, read off LTM.
        self._store = getattr(long_term_memory, "store", None)
        self._tenant_id = getattr(long_term_memory, "tenant_id", "default")
        self._agent_id = getattr(long_term_memory, "agent_id", "default")

        # Bounded ring of recently added memories (observability / show()).
        self.recent: deque[Memory] = deque(maxlen=recent_maxlen)

        self._rf_semaphore = asyncio.Semaphore(rf_concurrency)
        self._worker_task: asyncio.Task[None] | None = None
        self._recovered = False
        self._closed = False
        # Only rows owned by this instance whose terminal status was not
        # confirmed. Retry their status writes, never sweep foreign live work.
        self._unconfirmed_failures: dict[int, int] = {}

    # -- public API ----------------------------------------------------------

    async def add(
        self,
        action: str,
        reference_frame: ReferenceFrame | None = None,
        *,
        namespace_id: str | None = None,
        session_id: str | None = None,
        source: str | None = None,
        provenance: MemoryProvenance | None = None,
        topic_id: int | None = None,
        api_key_id: int | None = None,
    ) -> None:
        """Fast-ack: commit the memory to the durable queue and return.

        Decomposition (when no RF is supplied) and persistence happen in the
        background. In no-store mode there is no queue — encodes synchronously.
        ``session_id``/``source`` ride to the worker for the add_events audit
        row (LIT-039); ``provenance`` (ADR-017) rides the same way and is
        persisted on the actions row.
        """
        if self._closed:
            raise RuntimeError("ShortTermMemory is closed")

        if self._store is None:
            await self._persist_synchronously(
                action, reference_frame, namespace_id, provenance, topic_id=topic_id
            )
            return

        rf_dict = reference_frame.to_dict() if reference_frame is not None else None
        await self._store.enqueue_inbox(
            self._tenant_id,
            self._agent_id,
            action,
            namespace_id,
            rf_dict,
            session_id=session_id,
            source=source,
            provenance=provenance.model_dump() if provenance is not None else None,
            topic_id=topic_id,
            **({"api_key_id": api_key_id} if api_key_id is not None else {}),
        )
        self._ensure_worker()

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
        """Enqueue a whole document for recursive decomposition (ADR-009).

        The document becomes a durable ``kind='document'`` work item at depth 0;
        the background worker decomposes it level by level, self-enqueuing each
        node's children (``session_id``/``source`` propagate to every node so
        each persisted leaf's add_events row carries them — LIT-039;
        document-level ``provenance`` propagates identically and applies to
        every persisted leaf — ADR-017). Requires a persistent store — there
        is no inbox in no-store mode, so document ingestion is unsupported
        there."""
        if self._closed:
            raise RuntimeError("ShortTermMemory is closed")
        if self._store is None:
            raise RuntimeError("document ingestion requires a persistent store")
        await self._store.enqueue_inbox(
            self._tenant_id,
            self._agent_id,
            text,
            namespace_id,
            kind="document",
            depth=0,
            session_id=session_id,
            source=source,
            provenance=provenance.model_dump() if provenance is not None else None,
            **({"api_key_id": api_key_id} if api_key_id is not None else {}),
        )
        self._ensure_worker()

    async def flush(self) -> None:
        """Wait until every memory accepted before this call is persisted (or
        marked failed). Raise if an owned row's failure status cannot be saved.
        No-op in no-store mode (adds are synchronous there)."""
        if self._store is None:
            return
        while True:
            self._ensure_worker()
            if self._worker_task is not None:
                await self._worker_task
            # Deliberately the narrow pending-only count (LIT-076): our own
            # worker exits only when nothing is claimable, so our rows are
            # done; counting a foreign process's 'processing' row here would
            # spin this loop until that process finishes or crashes out.
            if await self._store.count_pending_inbox(self._tenant_id, self._agent_id):
                continue
            return

    async def aclose(self) -> None:
        """Drain the queue, stop the worker, and reject further adds. Idempotent."""
        self._closed = True
        await self.flush()
        task = self._worker_task
        if task is not None:
            await task

    def show(self) -> None:
        logger.info("STM recent ({} items): {}", len(self.recent), list(self.recent))

    # -- worker (durable mode) -----------------------------------------------

    def _ensure_worker(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._worker())
            # add() is fast-ack and may never be followed by flush(). Observe
            # background exceptions without suppressing await/flush failures.
            self._worker_task.add_done_callback(self._observe_worker)

    @staticmethod
    def _observe_worker(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            logger.error("Inbox worker stopped; drain required")

    async def _worker(self) -> None:
        """Single consumer: claim FIFO, RF-generate in parallel, persist serially.

        Crash recovery (reset orphaned 'processing' rows) runs once per
        instance, before the first batch."""
        for inbox_id, generation in tuple(self._unconfirmed_failures.items()):
            try:
                owned = await self._store.fail_inbox(
                    inbox_id, "row processing failed", claim_generation=generation
                )
            except Exception:
                logger.error("Inbox failure status update failed (id={})", inbox_id)
            else:
                if owned is False:
                    logger.info("Inbox claim lost (id={})", inbox_id)
                del self._unconfirmed_failures[inbox_id]

        if not self._recovered:
            self._recovered = True
            try:
                await self._store.recover_stuck_inbox(
                    self._tenant_id, self._agent_id, self._stuck_timeout_seconds
                )
            except Exception:
                logger.warning("Inbox crash-recovery sweep failed; continuing")

        while True:
            batch = await self._store.claim_inbox_batch(
                self._tenant_id, self._agent_id, self._claim_batch_size
            )
            if not batch:
                if self._unconfirmed_failures:
                    # Peers drained, but acknowledging this batch would hide
                    # durable processing rows. Keep their ids for the next drain.
                    raise RuntimeError("Inbox failure status update unconfirmed")
                # Atomic with return (no awaits between): a concurrent add()
                # sees either pending rows or no worker, and restarts one.
                self._worker_task = None
                return

            # RF generation runs in parallel for rows without a supplied frame;
            # persistence below stays strictly serial in id order.
            rf_tasks: dict[int, asyncio.Task] = {}
            if self._rf_generator is not None:
                for row in batch:
                    # Only ordinary memory rows pre-generate an RF; document
                    # rows carry parent context in reference_frame and decompose
                    # via the splitter (ADR-009).
                    if (
                        row.get("kind", "memory") == "memory"
                        and row["reference_frame"] is None
                    ):
                        rf_tasks[row["id"]] = asyncio.create_task(
                            self._generate_rf(row["content"])
                        )
            try:
                for row in batch:
                    try:
                        await self._process_row(row, rf_tasks.get(row["id"]))
                    except Exception:
                        # A malformed row must not kill the consumer or strand
                        # its peers. Validation errors may contain sensitive input.
                        logger.error("Inbox row processing failed (id={})", row["id"])
                        self._unconfirmed_failures[row["id"]] = row["claim_generation"]
                        try:
                            owned = await self._store.fail_inbox(
                                row["id"],
                                "row processing failed",
                                claim_generation=row["claim_generation"],
                            )
                        except Exception:
                            # Still attempt peers, then surface an explicit drain
                            # failure unless the terminal status is confirmed.
                            logger.error(
                                "Inbox failure status update failed (id={})", row["id"]
                            )
                        else:
                            if owned is False:
                                logger.info("Inbox claim lost (id={})", row["id"])
                            self._unconfirmed_failures.pop(row["id"], None)
            finally:
                # Cancellation is not a row failure. Propagate it after reaping
                # speculative RF tasks owned by this batch.
                for task in rf_tasks.values():
                    if not task.done():
                        task.cancel()
                if rf_tasks:
                    await asyncio.gather(*rf_tasks.values(), return_exceptions=True)

    async def _process_row(self, row: dict, rf_task: asyncio.Task | None) -> None:
        if row.get("kind", "memory") == "document":
            await self._process_document_row(row)
            return
        if row["reference_frame"] is not None:
            rf = ReferenceFrame.from_dict(row["reference_frame"])
        elif rf_task is not None:
            rf = await rf_task  # _generate_rf never raises
        else:
            rf = ReferenceFrame()
        memory = Memory(
            action=row["content"],
            reference_frame=rf,
            provenance=_provenance_for(row["content"], row.get("provenance")),
        )
        self.recent.append(memory)
        started = time.monotonic()
        ok, error, info = await self._encode_with_retry(
            memory, row["namespace_id"], topic_id=row.get("topic_id")
        )
        if ok:
            await self._log_add_event(
                row, rf, info, duration_ms=round((time.monotonic() - started) * 1000)
            )
            await self._store.complete_inbox(
                row["id"], claim_generation=row["claim_generation"]
            )
        else:
            await self._store.fail_inbox(
                row["id"], error, claim_generation=row["claim_generation"]
            )

    async def _process_document_row(self, row: dict) -> None:
        """Decompose one document node, then self-enqueue or persist (ADR-009).

        Atomic leaves persist their canonical self-contained text (falling
        back to the raw content) with their context-enriched RF; internal
        nodes enqueue their children as further ``kind='document'`` rows,
        threading this node's RF *and prose gist* through as the children's
        context (LIT-042). Either way the row completes — the recursion lives
        in the durable queue.
        """
        if self._splitter is None:
            await self._store.fail_inbox(
                row["id"],
                "no document splitter configured",
                claim_generation=row["claim_generation"],
            )
            return

        parent_rf: ReferenceFrame | None = None
        parent_gist: str | None = None
        ctx = row["reference_frame"]
        if ctx is not None:
            if "rf" in ctx:
                parent_rf = ReferenceFrame.from_dict(ctx["rf"] or {})
                parent_gist = ctx.get("gist")
            else:
                # Legacy in-flight rows carry the parent RF dict directly.
                parent_rf = ReferenceFrame.from_dict(ctx)
        depth = row.get("depth", 0)
        result = await decompose_step(
            row["content"],
            splitter=self._splitter,
            parent_rf=parent_rf,
            parent_gist=parent_gist,
            depth=depth,
            max_depth=self._max_doc_depth,
        )

        if result.is_atomic:
            # A leaf: persist the canonical text, falling back to raw content
            # (skip blank — nothing to embed).
            leaf_text = (result.text or row["content"]).strip()
            if leaf_text:
                fragment = looks_fragmentary(leaf_text)
                if fragment:
                    logger.warning(
                        "Persisting fragment-shaped document leaf (inbox id={}): {!r}",
                        row["id"],
                        leaf_text,
                    )
                memory = Memory(
                    action=leaf_text,
                    reference_frame=result.reference_frame,
                    provenance=_provenance_for(leaf_text, row.get("provenance")),
                )
                self.recent.append(memory)
                started = time.monotonic()
                ok, error, info = await self._encode_with_retry(
                    memory, row["namespace_id"], topic_id=row.get("topic_id")
                )
                if not ok:
                    await self._store.fail_inbox(
                        row["id"], error, claim_generation=row["claim_generation"]
                    )
                    return
                await self._log_add_event(
                    row,
                    result.reference_frame,
                    info,
                    duration_ms=round((time.monotonic() - started) * 1000),
                    fragment=fragment,
                )
        else:
            # Internal node: enqueue children with this node's RF + gist as
            # context. The envelope shape {"rf": ..., "gist": ...} is detected
            # by the "rf" key above (legacy rows are plain RF dicts).
            parent_ctx = {
                "rf": result.reference_frame.to_dict(),
                "gist": result.gist,
            }
            for child in result.children:
                await self._store.enqueue_inbox(
                    self._tenant_id,
                    self._agent_id,
                    child,
                    row["namespace_id"],
                    reference_frame=parent_ctx,
                    kind="document",
                    depth=depth + 1,
                    session_id=row.get("session_id"),
                    source=row.get("source"),
                    provenance=row.get("provenance"),
                    topic_id=row.get("topic_id"),
                    **(
                        {"api_key_id": row["api_key_id"]}
                        if row.get("api_key_id") is not None
                        else {}
                    ),
                )
        await self._store.complete_inbox(
            row["id"], claim_generation=row["claim_generation"]
        )

    # -- no-store (synchronous) mode -----------------------------------------

    async def _persist_synchronously(
        self,
        action: str,
        reference_frame: ReferenceFrame | None,
        namespace_id: str | None,
        provenance: MemoryProvenance | None = None,
        *,
        topic_id: int | None = None,
    ) -> None:
        if reference_frame is not None:
            rf = reference_frame
        elif self._rf_generator is not None:
            rf = await self._generate_rf(action)
        else:
            rf = ReferenceFrame()
        memory = Memory(
            action=action,
            reference_frame=rf,
            provenance=_provenance_for(action, provenance),
        )
        self.recent.append(memory)
        ok, error, _ = await self._encode_with_retry(
            memory, namespace_id, topic_id=topic_id
        )
        if not ok:
            logger.error("Failed to encode memory (no-store): {}; {}", action, error)

    # -- shared helpers ------------------------------------------------------

    async def _generate_rf(self, action: str) -> ReferenceFrame:
        """Decompose with bounded parallelism. Never raises: after the retry
        budget, falls back to an empty RF (the memory is kept either way)."""
        async with self._rf_semaphore:
            for attempt in range(1, self._persist_attempts + 1):
                try:
                    return await self._rf_generator(action)  # type: ignore[misc]
                except Exception as exc:
                    if attempt < self._persist_attempts:
                        await asyncio.sleep(self._retry_backoff_base * attempt)
                    else:
                        logger.warning(
                            "RF generation failed after {} attempts for {!r}: {}; "
                            "persisting with empty reference frame",
                            attempt,
                            action,
                            exc,
                        )
        return ReferenceFrame()

    async def _encode_with_retry(
        self,
        memory: Memory,
        namespace_id: str | None,
        topic_id: int | None = None,
    ) -> tuple[bool, str, dict | None]:
        """Encode + persist with retries.

        Returns (success, last_error, audit_info) — audit_info is the
        encoder's {action_id, links_created, linked_action_ids, salience}
        for the add_events trail (LIT-039), or None (no-store / failure).
        """
        last_error = ""
        for attempt in range(1, self._persist_attempts + 1):
            try:
                info = await self._encoder.encode(
                    memory,
                    self._long_term_memory,
                    self._embedder,
                    namespace_id=namespace_id,
                    topic_id=topic_id,
                )
                return True, "", info
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < self._persist_attempts:
                    await asyncio.sleep(self._retry_backoff_base * attempt)
                else:
                    logger.error(
                        "Persist failed after {} attempts for {!r}: {} "
                        "(inbox row kept as 'failed' for recovery)",
                        attempt,
                        memory.action,
                        exc,
                    )
        return False, last_error, None

    async def _log_add_event(
        self,
        row: dict,
        rf: ReferenceFrame,
        info: dict | None,
        *,
        duration_ms: int,
        fragment: bool | None = None,
    ) -> None:
        """Write the add_events audit row for a persisted memory (LIT-039).

        Best-effort: a missing store method (older fakes) or a logging fault
        must never fail the persist path.
        """
        log = getattr(self._store, "log_add_event", None)
        if log is None:
            return
        info = info or {}
        extra = {}
        if row.get("api_key_id") is not None:
            extra["api_key_id"] = row["api_key_id"]
        try:
            await log(
                self._tenant_id,
                agent_id=self._agent_id,
                namespace_id=row["namespace_id"],
                action_id=info.get("action_id"),
                session_id=row.get("session_id"),
                source=row.get("source"),
                rf=rf.to_dict(),
                salience=info.get("salience"),
                links_created=info.get("links_created"),
                linked_action_ids=info.get("linked_action_ids"),
                duration_ms=duration_ms,
                fragment=fragment,
                provenance=row.get("provenance"),
                **extra,
            )
        except Exception:
            logger.warning("add_events logging failed; continuing")
