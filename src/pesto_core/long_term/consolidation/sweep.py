"""Tenant × scope iteration for the scheduled dream sweep (ADR-016).

The orchestration behind ``scripts/dream_sweep.py``: janitor first, then one
dream pass per idle scope. The actual pass is injected as a callback so this
module needs no embedder/LLM and is unit-testable against a fake store.

Idle gating (per design review, 2026-07-09): a scope is skipped only when
inbox work is in flight — there is deliberately no cooldown, because a
frequently-used scope accumulates memories faster and *benefits* from
dreaming more often. Scope-granular (PR #132 review): namespace writes flow
through agent inboxes, but each inbox row carries its destination
``namespace_id`` and the two scopes never overlap in query results, so an
agent scope checks only its agent-scoped rows and a namespace scope checks
only the rows destined for it — one agent's private write no longer reads
every namespace in the tenant as busy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Awaitable, Callable

from loguru import logger

from .janitor import clean_stale_dream_runs
from .persist import DREAM_AGENT_SENTINEL

if TYPE_CHECKING:
    from ..store import MemoryStore

# dream_scope(tenant_id, agent_id, namespace_id) -> report dict.
# Exactly one of agent_id / namespace_id is non-None (the Dreamer scope rule).
DreamScope = Callable[[str, str | None, str | None], Awaitable[dict]]


@dataclass
class SweepReport:
    tenants_seen: int = 0
    scopes_dreamed: int = 0
    scopes_skipped_busy: int = 0
    scopes_failed: int = 0
    runs_expired: int = 0
    orphan_gists_deleted: int = 0
    reports: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "tenants_seen": self.tenants_seen,
            "scopes_dreamed": self.scopes_dreamed,
            "scopes_skipped_busy": self.scopes_skipped_busy,
            "scopes_failed": self.scopes_failed,
            "runs_expired": self.runs_expired,
            "orphan_gists_deleted": self.orphan_gists_deleted,
        }


async def run_sweep(
    store: "MemoryStore",
    dream_scope: DreamScope,
    *,
    janitor_lease_hours: float = 2.0,
    inflight_max_age_seconds: float = 300.0,
) -> SweepReport:
    """One full sweep: for every tenant, clean up dead runs, then dream every
    idle scope (agents + namespaces). Failures are contained per scope — one
    bad tenant or scope never stops the sweep.

    ``inflight_max_age_seconds`` bounds the busy-check: a 'processing' inbox
    row locked longer than this is a dead worker's orphan (the same threshold
    ``recover_stuck_inbox`` uses — keep it matching ``ShortTermMemory``'s
    ``stuck_timeout_seconds``, default 300 s) and no longer blocks dreaming.
    Without the bound, a crashed write parks its scope until a new worker
    happens to start for that agent (PR #132 review)."""
    report = SweepReport()
    for tenant_id in await store.list_tenants():
        report.tenants_seen += 1
        try:
            await _sweep_tenant(
                store,
                dream_scope,
                tenant_id,
                report,
                janitor_lease_hours=janitor_lease_hours,
                inflight_max_age_seconds=inflight_max_age_seconds,
            )
        except Exception:
            report.scopes_failed += 1
            logger.exception("dream sweep: tenant {} failed", tenant_id)
    logger.info("dream sweep done → {}", report.as_dict())
    return report


async def _sweep_tenant(
    store: "MemoryStore",
    dream_scope: DreamScope,
    tenant_id: str,
    report: SweepReport,
    *,
    janitor_lease_hours: float,
    inflight_max_age_seconds: float,
) -> None:
    janitor = await clean_stale_dream_runs(
        store, tenant_id, older_than_hours=janitor_lease_hours
    )
    report.runs_expired += janitor.runs_expired
    report.orphan_gists_deleted += janitor.orphan_gists_deleted

    # The sentinel is the author of namespace gists, not a real agent space.
    agents = [
        a for a in await store.list_agents(tenant_id) if a != DREAM_AGENT_SENTINEL
    ]
    # In-flight, not just pending (LIT-076): a claimed row is still being
    # written, and dreaming against a half-written scope is exactly what
    # this guard exists to prevent. Age-bounded: a 'processing' row older
    # than the stuck timeout is already "dead worker" by recover_stuck_inbox's
    # definition — counting it busy would park dreaming until a new worker
    # starts for the scope, since recovery only runs on worker start.
    # Scope-granular (PR #132 review): each check counts only the rows
    # destined for that scope, so one busy agent no longer skips every
    # namespace. One COUNT per scope — batch into a single GROUP BY when
    # LIT-050 lands.
    for agent_id in agents:
        busy = await store.count_inflight_inbox_for_scope(
            tenant_id,
            agent_id=agent_id,
            max_processing_age_seconds=inflight_max_age_seconds,
        )
        if busy > 0:
            report.scopes_skipped_busy += 1
            continue
        await _dream_one(dream_scope, tenant_id, agent_id, None, report)

    for ns in await store.list_namespaces(tenant_id):
        busy = await store.count_inflight_inbox_for_scope(
            tenant_id,
            namespace_id=ns["namespace_id"],
            max_processing_age_seconds=inflight_max_age_seconds,
        )
        if busy > 0:
            report.scopes_skipped_busy += 1
            continue
        await _dream_one(dream_scope, tenant_id, None, ns["namespace_id"], report)


async def _dream_one(
    dream_scope: DreamScope,
    tenant_id: str,
    agent_id: str | None,
    namespace_id: str | None,
    report: SweepReport,
) -> None:
    try:
        result = await dream_scope(tenant_id, agent_id, namespace_id)
        if result.get("skipped"):
            # The scope's running lease was held (e.g. a manual dream pass in
            # flight) — the pass wrote nothing; count it with the busy skips.
            report.scopes_skipped_busy += 1
            return
        report.scopes_dreamed += 1
        report.reports.append(result)
    except Exception:
        report.scopes_failed += 1
        logger.exception(
            "dream sweep: scope failed (tenant {}, agent {}, namespace {})",
            tenant_id,
            agent_id,
            namespace_id,
        )
