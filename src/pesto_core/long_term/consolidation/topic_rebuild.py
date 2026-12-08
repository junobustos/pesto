"""Rebuild one topic's current gist under a per-topic lease.

A new attached memory marks the topic pending. A namespace dream pass, or an
explicit ``rebuild_topic_gist`` call, claims that topic and publishes through
``set_topic_gist``. The claim is generation-fenced: publish and finish succeed
only while this worker still owns the row. A crash leaves the row processing;
recovery returns it to pending without resetting the generation, so the
crashed worker cannot finish or publish afterwards.

The same sources publish at most one gist. A retry whose fingerprint matches
the gist already stored does not write another version. Invalid model output
leaves the current gist in place and records the failure on the topic.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Awaitable, Callable

from loguru import logger

from ..salience import combine_evidence
from ..topics import TopicError, dream_may_overwrite_gist
from .prompts import TOPIC_GIST_SCHEMA, parse_topic_gist, topic_gist_prompt

if TYPE_CHECKING:
    from ...embed import Embedder
    from ...llm.base import LLMClient
    from ..store import MemoryStore

BeforePublish = Callable[[dict], Awaitable[None]]

# A gist call on a small CPU can run for minutes. Shorter than the dream
# scope lease (2 hours) and longer than the inbox stuck timeout (5 minutes),
# so a live rebuild is not stolen and a dead one is not held overnight.
DEFAULT_REBUILD_LEASE_SECONDS = 900
DEFAULT_REBUILD_BATCH = 8


class TopicRebuilder:
    def __init__(
        self,
        store: "MemoryStore",
        embedder: "Embedder",
        llm_client: "LLMClient",
        tenant_id: str,
        *,
        agent_id: str,
        lease_seconds: float = DEFAULT_REBUILD_LEASE_SECONDS,
        before_publish: BeforePublish | None = None,
    ) -> None:
        self.store = store
        self.embedder = embedder
        self.llm = llm_client
        self.tenant_id = tenant_id
        self.agent_id = agent_id
        self.lease_seconds = lease_seconds
        # Test seam: runs after the gist is validated and before compare-and-swap,
        # so a manual edit can land while this worker still holds the lease.
        self.before_publish = before_publish

    async def rebuild_pending(
        self, namespace_id: str, *, limit: int = DEFAULT_REBUILD_BATCH
    ) -> list[dict]:
        """Rebuild up to ``limit`` pending topics in one namespace."""
        await self.store.recover_stuck_topic_rebuilds(
            self.tenant_id,
            older_than_seconds=self.lease_seconds,
            namespace_id=namespace_id,
        )
        results = []
        for _ in range(limit):
            claim = await self.store.claim_topic_rebuild(
                self.tenant_id, namespace_id=namespace_id
            )
            if claim is None:
                break
            results.append(await self._run(claim))
        return results

    async def rebuild_slug(self, namespace_id: str, slug: str) -> dict:
        """Rebuild one topic now, including a topic that is not pending.

        Returns ``busy`` when another worker owns the lease. Does not wait.
        """
        await self.store.recover_stuck_topic_rebuilds(
            self.tenant_id,
            older_than_seconds=self.lease_seconds,
            namespace_id=namespace_id,
        )
        claim = await self.store.claim_topic_rebuild(
            self.tenant_id,
            namespace_id=namespace_id,
            slug=slug,
            include_idle=True,
        )
        if claim is None:
            topic = await self.store.find_topic(self.tenant_id, namespace_id, slug)
            if topic is None:
                raise TopicError("topic not found", status_code=404)
            return _status(
                "busy",
                topic,
                gist_revision=topic["gist_revision"],
            )
        return await self._run(claim)

    async def _run(self, claim: dict) -> dict:
        try:
            return await self._run_claimed(claim)
        except Exception as exc:
            logger.exception(
                "topic rebuild failed for {} before publish", claim.get("slug")
            )
            await self.store.finish_topic_rebuild(
                claim["topic_id"],
                claim_generation=claim["claim_generation"],
                error=f"rebuild failed: {exc}",
            )
            return _status("failed", claim, error=str(exc))

    async def _run_claimed(self, claim: dict) -> dict:
        if not claim["sources"]:
            await self._finish(claim, error="no source memories")
            return _status("no_sources", claim, error="no source memories")

        if (
            claim["published_fingerprint"]
            and claim["published_fingerprint"] == claim["fingerprint"]
            and claim["gist_revision"] > 0
        ):
            await self._finish(claim)
            return _status("unchanged", claim)

        if not dream_may_overwrite_gist(
            gist_revision=claim["gist_revision"],
            current_gist_id=claim["current_gist_id"],
            pinned=claim["pinned"],
            gist_origin=claim["gist_origin"],
            allow_dream_overwrite=claim["allow_dream_overwrite"],
        ):
            await self._finish(claim)
            return _status("skipped_protected", claim)

        prompt = topic_gist_prompt(
            [source["text"] for source in claim["sources"]],
            [
                (edge["left_text"], edge["right_text"])
                for edge in claim["contradictions"]
            ],
        )
        try:
            response = await self.llm.generate(
                prompt, temperature=0.0, response_schema=TOPIC_GIST_SCHEMA
            )
        except Exception as exc:
            message = f"gist generation failed: {exc}"
            await self._finish(claim, error=message)
            return _status("failed", claim, error=message)

        try:
            gist_text = parse_topic_gist(response)
        except (ValueError, TypeError, TopicError) as exc:
            message = f"invalid gist output: {exc}"
            await self._finish(claim, error=message)
            return _status("invalid_output", claim, error=message)

        try:
            embedding = list((await self.embedder.embed_batch([gist_text]))[0])
        except Exception as exc:
            message = f"gist embedding failed: {exc}"
            await self._finish(claim, error=message)
            return _status("failed", claim, error=message)

        if self.before_publish is not None:
            await self.before_publish(claim)

        salience = max((source["salience"] for source in claim["sources"]), default=0.5)
        provenance = {
            "v": 1,
            "source_type": "derived",
            "source_id": f"wiki:{claim['slug']}",
            "verified": False,
            "evidence_count": combine_evidence(
                [source.get("provenance") for source in claim["sources"]]
            ),
            "rebuild_fingerprint": claim["fingerprint"],
        }
        try:
            page = await self.store.set_topic_gist(
                self.tenant_id,
                claim["namespace_id"],
                claim["slug"],
                gist_text,
                claim["gist_revision"],
                self.agent_id,
                text_embedding=embedding,
                origin="dream",
                source_ids=[source["action_id"] for source in claim["sources"]],
                provenance=provenance,
                salience=salience,
                claim_generation=claim["claim_generation"],
                enforce_protection=True,
            )
        except TopicError as exc:
            if exc.code == "claim_lost":
                return _status("claim_lost", claim, error=exc.detail)
            if exc.code == "protected":
                await self._finish(claim)
                return _status("skipped_protected", claim)
            if exc.code == "conflict" or exc.status_code == 409:
                await self._finish(claim, error=exc.detail, requeue=True)
                return _status(
                    "conflict",
                    claim,
                    error=exc.detail,
                    gist_revision=exc.gist_revision,
                )
            await self._finish(claim, error=exc.detail)
            return _status("failed", claim, error=exc.detail)

        await self._finish(claim)
        return _status(
            "published",
            claim,
            gist_revision=page["gist_revision"],
            gist_action_id=page["current_gist_id"],
        )

    async def _finish(
        self, claim: dict, *, error: str | None = None, requeue: bool = False
    ) -> None:
        await self.store.finish_topic_rebuild(
            claim["topic_id"],
            claim_generation=claim["claim_generation"],
            error=error,
            requeue=requeue,
        )


def _status(
    status: str,
    claim_or_topic: dict,
    *,
    error: str | None = None,
    gist_revision: int | None = None,
    gist_action_id: int | None = None,
) -> dict:
    revision = gist_revision
    if revision is None:
        revision = claim_or_topic.get("gist_revision")
    return {
        "status": status,
        "slug": claim_or_topic.get("slug"),
        "topic_id": claim_or_topic.get("topic_id"),
        "gist_revision": revision,
        "gist_action_id": gist_action_id
        if gist_action_id is not None
        else claim_or_topic.get("current_gist_id"),
        "error": error,
    }
