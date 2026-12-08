"""Unit tests for the scheduled dream sweep's tenant × scope iteration
(ADR-016). The dream pass itself is a stub — under test here is which scopes
get dreamed, which are skipped as busy, and failure containment.
"""

from __future__ import annotations

from pesto_core.long_term.consolidation import run_sweep
from pesto_core.long_term.consolidation.persist import DREAM_AGENT_SENTINEL


class FakeSweepStore:
    def __init__(self):
        self.tenants: list[str] = []
        self.agents: dict[str, list[str]] = {}
        self.namespaces: dict[str, list[dict]] = {}
        self.inflight: dict[tuple[str, str], int] = {}
        self.ns_inflight: dict[tuple[str, str], int] = {}
        self.inflight_age_bounds: list[float | None] = []
        self.stale: dict[str, list[dict]] = {}

    async def list_tenants(self):
        return self.tenants

    async def list_agents(self, tenant_id):
        return self.agents.get(tenant_id, [])

    async def list_namespaces(self, tenant_id):
        return self.namespaces.get(tenant_id, [])

    async def count_inflight_inbox_for_scope(
        self,
        tenant_id,
        *,
        agent_id=None,
        namespace_id=None,
        max_processing_age_seconds=None,
    ):
        assert (agent_id is None) != (namespace_id is None)
        self.inflight_age_bounds.append(max_processing_age_seconds)
        if agent_id is not None:
            return self.inflight.get((tenant_id, agent_id), 0)
        return self.ns_inflight.get((tenant_id, namespace_id), 0)

    async def find_stale_dream_runs(self, tenant_id, *, older_than_hours=2.0):
        return self.stale.get(tenant_id, [])

    async def get_run_derived_ids(self, tenant_id, run_id):
        return set()

    async def delete_memory_if_underived(self, tenant_id, action_id):
        return True

    async def finish_dream_run(self, tenant_id, run_id, *, status, report=None):
        pass

    async def clear_pending_gists(self, tenant_id, run_id):
        pass


def _collector():
    calls: list[tuple[str, str | None, str | None]] = []

    async def dream_scope(tenant_id, agent_id, namespace_id):
        calls.append((tenant_id, agent_id, namespace_id))
        return {"scope": agent_id or namespace_id}

    return calls, dream_scope


async def test_sweep_covers_agents_and_namespaces():
    store = FakeSweepStore()
    store.tenants = ["t1", "t2"]
    store.agents = {"t1": ["a1", "a2"], "t2": ["a1"]}
    store.namespaces = {"t1": [{"namespace_id": "n1"}]}
    calls, dream_scope = _collector()

    report = await run_sweep(store, dream_scope)

    assert calls == [
        ("t1", "a1", None),
        ("t1", "a2", None),
        ("t1", None, "n1"),
        ("t2", "a1", None),
    ]
    assert report.tenants_seen == 2
    assert report.scopes_dreamed == 4
    assert report.scopes_skipped_busy == 0


async def test_sweep_excludes_dream_sentinel_agent():
    """'__dream__' authors namespace gists; it is not a real agent space."""
    store = FakeSweepStore()
    store.tenants = ["t1"]
    store.agents = {"t1": [DREAM_AGENT_SENTINEL, "a1"]}
    calls, dream_scope = _collector()

    await run_sweep(store, dream_scope)

    assert calls == [("t1", "a1", None)]


async def test_busy_agent_no_longer_blocks_namespaces():
    """PR #132 review (blast radius): a busy agent scope is skipped, but a
    namespace whose own rows are idle still dreams — inbox rows carry their
    destination namespace_id, and an agent-scoped write cannot affect a
    namespace scope (the scopes never overlap in query results)."""
    store = FakeSweepStore()
    store.tenants = ["t1"]
    store.agents = {"t1": ["a1", "a2"]}
    store.namespaces = {"t1": [{"namespace_id": "n1"}]}
    store.inflight[("t1", "a1")] = 3
    calls, dream_scope = _collector()

    report = await run_sweep(store, dream_scope)

    assert calls == [("t1", "a2", None), ("t1", None, "n1")]
    assert report.scopes_dreamed == 2
    assert report.scopes_skipped_busy == 1  # a1 only


async def test_busy_namespace_skipped_others_dream():
    """PR #132 review (blast radius): a namespace with an in-flight write
    destined for it is skipped; sibling namespaces and idle agents dream."""
    store = FakeSweepStore()
    store.tenants = ["t1"]
    store.agents = {"t1": ["a1"]}
    store.namespaces = {"t1": [{"namespace_id": "n1"}, {"namespace_id": "n2"}]}
    store.ns_inflight[("t1", "n1")] = 1
    calls, dream_scope = _collector()

    report = await run_sweep(store, dream_scope)

    assert calls == [("t1", "a1", None), ("t1", None, "n2")]
    assert report.scopes_dreamed == 2
    assert report.scopes_skipped_busy == 1  # n1 only


async def test_mid_write_agent_skipped_via_inflight_count():
    """LIT-076: the busy-check asks for the in-flight count (pending +
    processing) — a row a worker has claimed but not yet persisted still
    reads busy. Counting only 'pending' let dreams start against
    half-written scopes. The store-level pending/processing distinction is
    covered in test_inbox_integration.py."""
    store = FakeSweepStore()
    store.tenants = ["t1"]
    store.agents = {"t1": ["mid-write"]}
    store.inflight[("t1", "mid-write")] = 1
    calls, dream_scope = _collector()

    report = await run_sweep(store, dream_scope)

    assert calls == []
    assert report.scopes_dreamed == 0
    assert report.scopes_skipped_busy == 1


async def test_busy_check_is_age_bounded():
    """PR #132 review: the busy-check bounds 'processing' rows by age — a row
    locked longer than what recover_stuck_inbox calls dead is an orphan, not
    a busy scope, and must not park dreaming until a new worker starts. The
    SQL-level exclusion is covered in test_inbox_integration.py; asserted
    here: the sweep actually passes the bound, defaulting to 300 s to match
    ShortTermMemory's stuck_timeout_seconds."""
    store = FakeSweepStore()
    store.tenants = ["t1"]
    store.agents = {"t1": ["a1"]}
    _, dream_scope = _collector()

    await run_sweep(store, dream_scope, inflight_max_age_seconds=123.0)
    assert store.inflight_age_bounds == [123.0]

    store.inflight_age_bounds.clear()
    await run_sweep(store, dream_scope)
    assert store.inflight_age_bounds == [300.0]


async def test_scope_failure_does_not_stop_the_sweep():
    store = FakeSweepStore()
    store.tenants = ["t1"]
    store.agents = {"t1": ["a1", "a2"]}
    calls: list[str] = []

    async def dream_scope(tenant_id, agent_id, namespace_id):
        if agent_id == "a1":
            raise RuntimeError("boom")
        calls.append(agent_id)
        return {}

    report = await run_sweep(store, dream_scope)

    assert calls == ["a2"]
    assert report.scopes_failed == 1
    assert report.scopes_dreamed == 1


async def test_janitor_counts_aggregate_into_sweep_report():
    store = FakeSweepStore()
    store.tenants = ["t1"]
    store.stale = {
        "t1": [{"run_id": "r1", "pending_gist_ids": [7], "status": "running"}]
    }
    _, dream_scope = _collector()

    report = await run_sweep(store, dream_scope)

    assert report.runs_expired == 1
    assert report.orphan_gists_deleted == 1


async def test_skipped_scope_report_counts_as_busy_not_dreamed():
    """A dream pass that returns a skipped report (its scope's running lease
    was held, PR #61 review) wrote nothing — the sweep must not count it as a
    dreamed scope or collect its empty report."""
    store = FakeSweepStore()
    store.tenants = ["t1"]
    store.agents = {"t1": ["a1", "a2"]}

    async def dream_scope(tenant_id, agent_id, namespace_id):
        if agent_id == "a1":
            return {"skipped": "another dream pass is running for this scope"}
        return {"scope": agent_id}

    report = await run_sweep(store, dream_scope)

    assert report.scopes_dreamed == 1
    assert report.scopes_skipped_busy == 1
    assert report.reports == [{"scope": "a2"}]
