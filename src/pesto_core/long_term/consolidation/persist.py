"""Persist a synthesized gist through the store (ADR-015 Phase 2).

A gist is a real memory: it goes into the same ``actions`` + domain tables as
any other, with precomputed per-domain embeddings, so retrieval treats it
identically. The one deviation from the ordinary add path is deliberate — the
gist's salience is inherited (max of its sources), not recomputed from its RF,
and its agent_id may be the ``__dream__`` sentinel for a namespace gist that no
single agent authored (ADR-015 scope decision).

Layering: imports flow memory_base → encoding → long_term, never upstream —
so this module cannot construct a ``Memory`` itself. The caller (the
``persist_gist`` closure wired by ``MemoryBase.dream()``) builds the Memory
object and passes it in; here it is duck-typed, exactly as ``store.add_memory``
already treats it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...reference_frame.schemas import DOMAINS
from ..schema import DREAM_AGENT_SENTINEL

if TYPE_CHECKING:
    from ...embed import Embedder
    from ...memory_base.schemas import Memory
    from ..store import MemoryStore

__all__ = ["DREAM_AGENT_SENTINEL", "store_gist"]


async def store_gist(
    store: "MemoryStore",
    embedder: "Embedder",
    tenant_id: str,
    memory: "Memory",
    salience: float,
    *,
    agent_id: str | None,
    namespace_id: str | None,
) -> int:
    """Embed the gist's action + RF values and insert it; return the action_id."""
    rf = memory.reference_frame
    rf_dict = rf.to_dict() if hasattr(rf, "to_dict") else dict(rf or {})
    domain_values: list[tuple[str, str]] = [
        (domain, v) for domain in DOMAINS for v in (rf_dict.get(domain) or []) if v
    ]

    # One batch, action first — mirrors Encoder.encode: the action vector is
    # the text_embedding that powers the capped whole-text vote (ADR-013).
    # Without it the gist would be invisible to exactly the retrieval channel
    # its archived sources participated in.
    vectors = await embedder.embed_batch(
        [memory.action] + [v for _, v in domain_values]
    )
    text_embedding = list(vectors[0])
    value_embeddings_by_domain: dict[str, list[tuple[str, list[float]]]] = {
        domain: [] for domain in DOMAINS
    }
    for (domain, value), vec in zip(domain_values, vectors[1:]):
        value_embeddings_by_domain[domain].append((value, list(vec)))

    effective_agent = (
        agent_id if namespace_id is None else (agent_id or DREAM_AGENT_SENTINEL)
    )
    info = await store.add_memory(
        tenant_id,
        effective_agent,
        memory,
        value_embeddings_by_domain,
        salience=salience,
        namespace_id=namespace_id,
        text_embedding=text_embedding,
    )
    return info["action_id"]
