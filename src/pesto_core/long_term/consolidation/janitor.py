"""Crash cleanup for dream passes (ADR-015 / ADR-016).

Demotion commits atomically (``store.demote_cluster``), so a dead pass can
leave exactly one bad artifact: a persisted gist whose run ended before its
demotion committed — no provenance, sources still live. ADR-015 plans for
this: "a crash between gist persistence and demotion can still leave an
orphaned gist for the next run to clean up." This is that cleanup, run at the
start of every scheduled sweep.

Two shapes of dead run are collected: hard kills (still 'running' past the
lease) and graceful failures whose own cleanup didn't finish ('failed' with a
non-empty pending list — the dreamer's failure path deletes its uncommitted
gists itself, but that cleanup can die too). After cleanup a run's pending
list is cleared so it is never rescanned.

Safety: the janitor never archives and never touches sources. An orphan gist
by definition demoted nothing (provenance and archive commit together), so
deleting it cannot lose covered memories. If a presumed-dead pass is actually
still running past its lease and later tries to demote, the provenance FK to
the deleted gist fails and the whole demotion rolls back — sources stay live.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from ..store import MemoryStore


@dataclass
class JanitorReport:
    runs_expired: int = 0
    orphan_gists_deleted: int = 0

    def as_dict(self) -> dict:
        return {
            "runs_expired": self.runs_expired,
            "orphan_gists_deleted": self.orphan_gists_deleted,
        }


async def clean_stale_dream_runs(
    store: "MemoryStore",
    tenant_id: str,
    *,
    older_than_hours: float = 2.0,
) -> JanitorReport:
    """Expire this tenant's dead dream runs and delete their orphan gists.

    A pending gist with no memory_derivations row for its run never had its
    demotion commit — delete it. One with derivations completed demotion and
    is a real memory — leave it. Every expired run is marked 'failed'.
    """
    report = JanitorReport()
    stale = await store.find_stale_dream_runs(
        tenant_id, older_than_hours=older_than_hours
    )
    for run in stale:
        run_id = run["run_id"]
        derived = await store.get_run_derived_ids(tenant_id, run_id)
        for gist_id in run["pending_gist_ids"]:
            if gist_id in derived:
                continue
            # Fenced delete: a zombie pass can commit its demotion between
            # the snapshot above and this call, making the gist a covering
            # memory. The store re-checks provenance atomically with the
            # delete — the snapshot is only an optimization.
            deleted = await store.delete_memory_if_underived(tenant_id, gist_id)
            if deleted:
                report.orphan_gists_deleted += 1
                logger.info(
                    "janitor: deleted orphan gist {} from dead run {} (tenant {})",
                    gist_id,
                    run_id,
                    tenant_id,
                )
        # Runs already 'failed' (their own cleanup died mid-way) only need
        # their pending list cleared; 'running' past the lease are expired too.
        if run.get("status") == "running":
            await store.finish_dream_run(
                tenant_id, run_id, status="failed", report=None
            )
            report.runs_expired += 1
        await store.clear_pending_gists(tenant_id, run_id)
    return report
