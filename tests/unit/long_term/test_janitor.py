"""Unit tests for the dream-run janitor (ADR-015 / ADR-016).

A crashed pass leaves a stale 'running' dream_runs row; its pending gists
without provenance never had demotion commit and must be deleted. The janitor
never touches sources and never archives.
"""

from __future__ import annotations

from pesto_core.long_term.consolidation import clean_stale_dream_runs


class FakeJanitorStore:
    def __init__(self):
        self.stale: list[dict] = []
        self.derived_by_run: dict[str, set[int]] = {}
        self.existing: set[int] = set()
        self.deleted: list[int] = []
        self.finished: list[tuple[str, str]] = []
        self.cleared: list[str] = []
        # provenance as of DELETE time — may differ from the snapshot that
        # get_run_derived_ids returned (the TOCTOU window the fence closes)
        self.derived_now: set[int] = set()

    async def find_stale_dream_runs(self, tenant_id, *, older_than_hours=2.0):
        return self.stale

    async def get_run_derived_ids(self, tenant_id, run_id):
        return self.derived_by_run.get(run_id, set())

    async def delete_memory_if_underived(self, tenant_id, action_id):
        if action_id in self.derived_now:
            return False
        self.deleted.append(action_id)
        existed = action_id in self.existing
        self.existing.discard(action_id)
        return existed

    async def finish_dream_run(self, tenant_id, run_id, *, status, report=None):
        self.finished.append((run_id, status))

    async def clear_pending_gists(self, tenant_id, run_id):
        self.cleared.append(run_id)


async def test_orphan_gist_deleted_and_run_expired():
    store = FakeJanitorStore()
    store.existing = {77}
    store.stale = [{"run_id": "r1", "pending_gist_ids": [77], "status": "running"}]

    report = await clean_stale_dream_runs(store, "t1")

    assert store.deleted == [77]
    assert store.finished == [("r1", "failed")]
    assert store.cleared == ["r1"]
    assert report.runs_expired == 1
    assert report.orphan_gists_deleted == 1


async def test_gist_with_provenance_is_left_alone():
    """Demotion committed (derivations exist) — the gist is a real memory
    covering archived sources; deleting it would violate the invariant."""
    store = FakeJanitorStore()
    store.existing = {77}
    store.stale = [{"run_id": "r1", "pending_gist_ids": [77], "status": "running"}]
    store.derived_by_run["r1"] = {77}

    report = await clean_stale_dream_runs(store, "t1")

    assert store.deleted == []
    assert store.finished == [("r1", "failed")]
    assert report.orphan_gists_deleted == 0


async def test_already_deleted_gist_not_counted():
    """A gate-rejected gist was deleted by the pass itself before the crash —
    the pending entry is stale but there is nothing to clean."""
    store = FakeJanitorStore()
    store.stale = [{"run_id": "r1", "pending_gist_ids": [77], "status": "running"}]

    report = await clean_stale_dream_runs(store, "t1")

    assert report.orphan_gists_deleted == 0
    assert report.runs_expired == 1


async def test_failed_run_with_leftover_pending_is_cleaned_not_re_expired():
    """A gracefully-failed run whose own cleanup died leaves 'failed' +
    pending gists (PR #61 review): the janitor deletes the orphans and clears
    the pending list, but must not double-count it as a newly expired run or
    flip its status again."""
    store = FakeJanitorStore()
    store.existing = {88}
    store.stale = [{"run_id": "r2", "pending_gist_ids": [88], "status": "failed"}]

    report = await clean_stale_dream_runs(store, "t1")

    assert store.deleted == [88]
    assert store.finished == []  # already terminal — status untouched
    assert store.cleared == ["r2"]
    assert report.runs_expired == 0
    assert report.orphan_gists_deleted == 1


async def test_demotion_committing_after_snapshot_survives_cleanup():
    """TOCTOU fence: a zombie pass's demote_cluster can commit between the
    janitor's provenance snapshot and its delete. The delete must check
    provenance AT DELETE TIME — an unfenced delete would CASCADE the fresh
    derivations away and strand archived sources with no covering gist."""
    store = FakeJanitorStore()
    store.existing = {77}
    store.stale = [{"run_id": "r1", "pending_gist_ids": [77], "status": "running"}]
    # the snapshot saw no provenance...
    store.derived_by_run["r1"] = set()
    # ...but by delete time the zombie's demotion has committed
    store.derived_now = {77}

    report = await clean_stale_dream_runs(store, "t1")

    assert 77 in store.existing  # the covering gist survived
    assert report.orphan_gists_deleted == 0


async def test_no_stale_runs_is_a_no_op():
    store = FakeJanitorStore()

    report = await clean_stale_dream_runs(store, "t1")

    assert report.runs_expired == 0
    assert report.orphan_gists_deleted == 0
    assert store.finished == []
