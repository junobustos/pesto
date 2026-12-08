"""Unit tests for post-extraction value resolution (LIT-043)."""

from unittest.mock import AsyncMock, MagicMock

from pesto_core.encoding import resolution
from pesto_core.encoding.resolution import (
    RESOLUTION_THRESHOLDS,
    ResolutionEvent,
    modifier_flip,
    normalize_value,
    resolve_reference_frame,
    snap_values,
)


def _rf(**overrides) -> dict:
    base = {
        "goals": [],
        "entities": [],
        "emotional_valence": [],
        "temporal_scope": [],
        "constraints": [],
        "field": "work",
    }
    base.update(overrides)
    return base


def _ltm(store, agent_id="agent-1", tenant_id="t1"):
    ltm = MagicMock()
    ltm.store = store
    ltm.agent_id = agent_id
    ltm.tenant_id = tenant_id
    return ltm


class FixedEmbedder:
    async def embed_batch(self, texts):
        return [[0.5] * 384 for _ in texts]


class TestNormalizeValue:
    def test_collapses_whitespace(self):
        assert normalize_value("  Enterprise   Customers ") == "Enterprise Customers"

    def test_strips_surrounding_quotes(self):
        assert normalize_value('"CSV importer"') == "CSV importer"
        assert normalize_value("'setup flow'") == "setup flow"

    def test_strips_trailing_punctuation(self):
        assert normalize_value("review cycle.") == "review cycle"
        assert normalize_value("legacy service,") == "legacy service"

    def test_preserves_proper_case(self):
        assert normalize_value("Northwind") == "Northwind"
        assert normalize_value("Q3 roadmap") == "Q3 roadmap"


class TestModifierFlip:
    """LIT-047: substitution shapes flip; addition/drop shapes don't."""

    def test_substitution_is_a_flip(self):
        assert modifier_flip("staging deploy", "production deploy")
        assert modifier_flip("unit tests", "integration tests")
        assert modifier_flip("Q3 roadmap", "Q4 roadmap")

    def test_flip_detected_in_any_token_position(self):
        assert modifier_flip("deploy to staging", "deploy to production")

    def test_addition_or_drop_is_not_a_flip(self):
        assert not modifier_flip("enterprise customers", "customers")
        assert not modifier_flip("the customers", "customers")
        assert not modifier_flip("customers", "enterprise customers")

    def test_disjoint_phrases_are_not_a_flip(self):
        assert not modifier_flip("customers", "clients")
        assert not modifier_flip("enterprise customers", "corporate clients")

    def test_identical_phrases_are_not_a_flip(self):
        assert not modifier_flip("staging deploy", "staging deploy")

    def test_casefolded_comparison(self):
        assert modifier_flip("Staging Deploy", "production deploy")
        assert not modifier_flip("The Customers", "the customers")

    def test_plural_folding_is_not_a_flip(self):
        assert not modifier_flip("enterprise customer", "enterprise customers")
        assert not modifier_flip("unit test", "unit tests")

    def test_short_tokens_never_plural_fold(self):
        # "its" vs "it" must not compare equal ("its deploy"/"it deploy"
        # is disjoint-modifier substitution, not inflection).
        assert modifier_flip("its deploy", "it deploy")


class TestSnapValues:
    def test_snaps_at_or_above_threshold(self):
        out = snap_values(
            "entities",
            ["enterprise customers"],
            [("customers", RESOLUTION_THRESHOLDS["entities"])],
        )
        assert out == ["customers"]

    def test_keeps_below_threshold(self):
        out = snap_values("entities", ["enterprise customers"], [("customers", 0.69)])
        assert out == ["enterprise customers"]

    def test_keeps_when_no_stored_neighbor(self):
        assert snap_values("entities", ["brand new thing"], [None]) == [
            "brand new thing"
        ]

    def test_unknown_domain_never_snaps(self):
        out = snap_values("goals", ["reduce churn"], [("reducing churn", 0.99)])
        assert out == ["reduce churn"]

    def test_post_snap_dedupe_preserves_first_occurrence(self):
        out = snap_values(
            "entities",
            ["customers", "enterprise customers"],
            [None, ("customers", 0.95)],
        )
        assert out == ["customers"]

    def test_modifier_flip_never_snaps_despite_high_similarity(self):
        # LIT-047 AC 1: the measured false merge — cos("staging deploy",
        # "production deploy") = 0.808 clears the 0.70 threshold but the
        # substitution shape blocks adoption.
        out = snap_values(
            "entities", ["staging deploy"], [("production deploy", 0.808)]
        )
        assert out == ["staging deploy"]

    def test_reserved_markers_do_not_snap_to_a_longer_phrase(self):
        assert snap_values("entities", ["job"], [("job offer", 0.99)]) == ["job"]
        assert snap_values("entities", ["job offer"], [("job", 0.99)]) == ["job offer"]
        assert snap_values("entities", ["identity"], [("identity theft", 0.99)]) == [
            "identity"
        ]
        assert snap_values("entities", ["job"], [("job", 1.0)]) == ["job"]

    def test_qualifier_addition_still_snaps(self):
        # LIT-047 AC 2: the merges the resolver exists for are untouched —
        # measured cos("the customers", "customers") = 0.943 and
        # cos("customers", "enterprise customers") = 0.772.
        assert snap_values("entities", ["the customers"], [("customers", 0.943)]) == [
            "customers"
        ]
        assert snap_values(
            "entities", ["enterprise customers"], [("customers", 0.772)]
        ) == ["customers"]

    def test_flip_guard_applies_in_constraints_domain_too(self):
        out = snap_values(
            "constraints", ["frontend freeze"], [("backend freeze", 0.85)]
        )
        assert out == ["frontend freeze"]


class TestResolveReferenceFrame:
    async def test_disabled_passthrough(self, monkeypatch):
        monkeypatch.setattr(resolution, "RESOLUTION_ENABLED", False)
        store = MagicMock()
        rf = _rf(entities=["  spaced  out  "])
        out = await resolve_reference_frame(rf, _ltm(store), FixedEmbedder())
        assert out == rf
        store.get_nearest_domain_value.assert_not_called()

    async def test_no_store_passthrough(self):
        rf = _rf(entities=["  spaced  out  "])
        out = await resolve_reference_frame(rf, _ltm(None), FixedEmbedder())
        assert out == rf

    async def test_normalizes_open_domains(self):
        store = MagicMock()
        store.get_nearest_domain_value = AsyncMock(return_value=None)
        rf = _rf(goals=["  reduce   churn. "], entities=['"CSV importer"'])
        out = await resolve_reference_frame(rf, _ltm(store), FixedEmbedder())
        assert out["goals"] == ["reduce churn"]
        assert out["entities"] == ["CSV importer"]

    async def test_snaps_entities_and_constraints_only(self):
        store = MagicMock()
        store.get_nearest_domain_value = AsyncMock(return_value=("customers", 0.9))
        rf = _rf(
            goals=["keep churn low"],
            entities=["enterprise customers"],
            constraints=["legacy dependency"],
        )
        out = await resolve_reference_frame(rf, _ltm(store), FixedEmbedder())
        assert out["entities"] == ["customers"]
        assert out["constraints"] == ["customers"]  # mock returns same hit
        assert out["goals"] == ["keep churn low"]  # goals never queried in Phase A
        queried_domains = {
            c.args[1] for c in store.get_nearest_domain_value.call_args_list
        }
        assert queried_domains == {"entities", "constraints"}

    async def test_namespace_scope_propagation(self):
        store = MagicMock()
        store.get_nearest_domain_value = AsyncMock(return_value=None)
        rf = _rf(entities=["thing"])
        await resolve_reference_frame(
            rf, _ltm(store), FixedEmbedder(), namespace_id="ns-1"
        )
        kwargs = store.get_nearest_domain_value.call_args.kwargs
        assert kwargs["namespace_id"] == "ns-1"
        assert kwargs["agent_id"] is None

    async def test_agent_scope_propagation(self):
        store = MagicMock()
        store.get_nearest_domain_value = AsyncMock(return_value=None)
        rf = _rf(entities=["thing"])
        await resolve_reference_frame(
            rf, _ltm(store, agent_id="agent-7"), FixedEmbedder()
        )
        kwargs = store.get_nearest_domain_value.call_args.kwargs
        assert kwargs["namespace_id"] is None
        assert kwargs["agent_id"] == "agent-7"

    async def test_modifier_flip_vetoed_through_resolve_path(self):
        # LIT-047 end to end: the store offers "production deploy" above
        # threshold; the guard keeps the raw value.
        store = MagicMock()
        store.get_nearest_domain_value = AsyncMock(
            return_value=("production deploy", 0.808)
        )
        rf = _rf(entities=["staging deploy"])
        out = await resolve_reference_frame(rf, _ltm(store), FixedEmbedder())
        assert out["entities"] == ["staging deploy"]

    async def test_empty_domains_no_store_calls(self):
        store = MagicMock()
        store.get_nearest_domain_value = AsyncMock(return_value=None)
        out = await resolve_reference_frame(_rf(), _ltm(store), FixedEmbedder())
        store.get_nearest_domain_value.assert_not_called()
        assert out["entities"] == []

    async def test_temporal_and_field_untouched(self):
        store = MagicMock()
        store.get_nearest_domain_value = AsyncMock(return_value=None)
        rf = _rf(temporal_scope=["Present "], field="Work")
        out = await resolve_reference_frame(rf, _ltm(store), FixedEmbedder())
        assert out["temporal_scope"] == ["Present "]
        assert out["field"] == "Work"


class TestResolutionEventSink:
    """ADR-018 §8: the sink records resolution decisions, never alters them."""

    def test_snap_emits_resolved_event(self):
        events: list[ResolutionEvent] = []
        snap_values(
            "entities",
            ["enterprise customers"],
            [("customers", 0.9)],
            record=events.append,
        )
        assert events == [
            ResolutionEvent(
                domain="entities",
                raw_value="enterprise customers",
                resolved_value="customers",
                minted=False,
                nearest_value="customers",
                similarity=0.9,
            )
        ]

    def test_below_threshold_emits_minted_event(self):
        events: list[ResolutionEvent] = []
        snap_values(
            "entities",
            ["enterprise customers"],
            [("customers", 0.69)],
            record=events.append,
        )
        assert len(events) == 1
        assert events[0].minted is True
        assert events[0].resolved_value == "enterprise customers"
        assert events[0].nearest_value == "customers"
        assert events[0].similarity == 0.69

    def test_no_neighbor_emits_minted_event(self):
        events: list[ResolutionEvent] = []
        snap_values("entities", ["brand new thing"], [None], record=events.append)
        assert len(events) == 1
        assert events[0].minted is True
        assert events[0].nearest_value is None
        assert events[0].similarity is None

    def test_exact_match_snap_counts_as_resolved_not_minted(self):
        events: list[ResolutionEvent] = []
        snap_values(
            "entities", ["customers"], [("customers", 1.0)], record=events.append
        )
        assert events[0].minted is False
        assert events[0].resolved_value == "customers"

    def test_guard_veto_emits_minted_event_with_flag(self):
        events: list[ResolutionEvent] = []
        snap_values(
            "entities",
            ["staging deploy"],
            [("production deploy", 0.808)],
            record=events.append,
        )
        assert events == [
            ResolutionEvent(
                domain="entities",
                raw_value="staging deploy",
                resolved_value="staging deploy",
                minted=True,
                nearest_value="production deploy",
                similarity=0.808,
                guard_vetoed=True,
            )
        ]

    def test_below_threshold_flip_shape_is_not_a_guard_veto(self):
        # The guard only fires on pairs that would otherwise snap; a
        # below-threshold miss stays an ordinary mint.
        events: list[ResolutionEvent] = []
        snap_values(
            "entities",
            ["staging deploy"],
            [("production deploy", 0.69)],
            record=events.append,
        )
        assert events[0].minted is True
        assert events[0].guard_vetoed is False

    def test_snap_event_reports_guard_not_vetoed(self):
        events: list[ResolutionEvent] = []
        snap_values(
            "entities",
            ["enterprise customers"],
            [("customers", 0.9)],
            record=events.append,
        )
        assert events[0].guard_vetoed is False

    def test_unresolvable_domain_emits_no_events(self):
        events: list[ResolutionEvent] = []
        snap_values(
            "goals", ["reduce churn"], [("reducing churn", 0.99)], record=events.append
        )
        assert events == []

    def test_record_never_changes_the_decision(self):
        args = ("entities", ["a", "b"], [("stored a", 0.95), None])
        assert snap_values(*args, record=lambda e: None) == snap_values(*args)

    async def test_sink_receives_events_from_resolve(self, monkeypatch):
        events: list[ResolutionEvent] = []
        monkeypatch.setattr(resolution, "RESOLUTION_EVENT_SINK", events.append)
        store = MagicMock()
        store.get_nearest_domain_value = AsyncMock(return_value=("customers", 0.9))
        rf = _rf(goals=["keep churn low"], entities=["enterprise customers"])
        out = await resolve_reference_frame(rf, _ltm(store), FixedEmbedder())
        assert out["entities"] == ["customers"]
        assert [e.domain for e in events] == ["entities"]
        assert events[0].minted is False

    async def test_no_events_on_passthrough_paths(self, monkeypatch):
        events: list[ResolutionEvent] = []
        monkeypatch.setattr(resolution, "RESOLUTION_EVENT_SINK", events.append)
        rf = _rf(entities=["thing"])
        await resolve_reference_frame(rf, _ltm(None), FixedEmbedder())
        monkeypatch.setattr(resolution, "RESOLUTION_ENABLED", False)
        await resolve_reference_frame(rf, _ltm(MagicMock()), FixedEmbedder())
        assert events == []

    async def test_resolve_output_identical_with_and_without_sink(self, monkeypatch):
        store = MagicMock()
        store.get_nearest_domain_value = AsyncMock(return_value=("customers", 0.9))
        rf = _rf(entities=["enterprise customers"], constraints=["legacy dependency"])
        without_sink = await resolve_reference_frame(rf, _ltm(store), FixedEmbedder())
        monkeypatch.setattr(resolution, "RESOLUTION_EVENT_SINK", lambda e: None)
        with_sink = await resolve_reference_frame(rf, _ltm(store), FixedEmbedder())
        assert with_sink == without_sink
