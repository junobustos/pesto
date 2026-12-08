"""Re-extract reference frames for memories that are already stored.

The action row stays: id, text, created_at, pin, retrieval counters,
namespace, and the sentence embedding are not rewritten. Domain rows are
replaced from a fresh extraction, then action_links for the scope are
rebuilt from linking tags. That rebuild uses the same overlap rules as a
new write: whole-word spans, the work marker, and the identity marker.
Valence and time still do not create an edge.

Callers page with after_id. A batch that fails extraction is skipped and
the cursor still advances, so a bad model response cannot wedge the loop.
Running the whole scope again is safe.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..reference_frame.logic import generate_reference_frame
from ..reference_frame.schemas import DOMAINS
from .salience import compute_salience

if TYPE_CHECKING:
    from ..embed import Embedder
    from ..llm.base import LLMClient
    from .store import MemoryStore


def _frame_is_empty(frame: dict) -> bool:
    if (frame.get("field") or "").strip():
        return False
    return not any(frame.get(domain) for domain in DOMAINS)


async def rederive_batch(
    store: "MemoryStore",
    embedder: "Embedder",
    llm_client: "LLMClient",
    tenant_id: str,
    *,
    agent_id: str | None = None,
    namespace_id: str | None = None,
    after_id: int = 0,
    limit: int = 25,
) -> dict:
    """Re-extract up to ``limit`` live memories with id greater than after_id.

    Returns a cursor. ``done`` is true when this page was short of ``limit``.
    Links for the whole scope are rebuilt after the page, including memories
    not on this page, so a partial run does not leave valence edges behind
    on notes that were already refreshed.
    """
    batch = await store.list_rederive_batch(
        tenant_id,
        agent_id=agent_id,
        namespace_id=namespace_id,
        after_id=after_id,
        limit=limit,
    )
    refreshed: list[int] = []
    skipped: list[int] = []
    for row in batch:
        frame = (
            await generate_reference_frame(row["text"], llm_client=llm_client)
        ).to_dict()
        if _frame_is_empty(frame):
            skipped.append(row["id"])
            continue
        embeddings: dict[str, list[tuple[str, list[float]]]] = {d: [] for d in DOMAINS}
        flat: list[tuple[str, str]] = []
        for domain in DOMAINS:
            for value in frame.get(domain) or []:
                text = str(value).strip()
                if text:
                    flat.append((domain, text))
        if flat:
            vectors = await embedder.embed_batch([text for _, text in flat])
            for (domain, text), vector in zip(flat, vectors):
                embeddings[domain].append((text, list(vector)))
        wrote = await store.replace_memory_frame(
            tenant_id,
            row["id"],
            embeddings,
            field=(frame.get("field") or "").strip() or None,
            salience=compute_salience(frame),
            agent_id=agent_id,
            namespace_id=namespace_id,
        )
        if wrote:
            refreshed.append(row["id"])
        else:
            skipped.append(row["id"])
    links = 0
    if hasattr(store, "rebuild_scope_links"):
        links = await store.rebuild_scope_links(
            tenant_id, agent_id=agent_id, namespace_id=namespace_id
        )
    next_after = batch[-1]["id"] if batch else after_id
    return {
        "processed": len(refreshed),
        "refreshed_ids": refreshed,
        "skipped_ids": skipped,
        "links": links,
        "next_after_id": next_after,
        "done": len(batch) < limit,
    }
