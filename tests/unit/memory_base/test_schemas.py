"""Unit tests for Memory schema."""

import pytest
from pydantic import ValidationError

from pesto_core.memory_base import Memory, MemoryProvenance
from pesto_core.reference_frame import ReferenceFrame


class TestMemoryFromDict:
    """from_dict should be callable as a classmethod (no instance needed)."""

    def test_from_dict_as_classmethod(self) -> None:
        data = {
            "action": "went to the store",
            "reference_frame": {
                "goals": ["buy groceries"],
                "entities": ["store"],
                "emotional_valence": ["neutral"],
                "temporal_scope": ["past"],
                "field": "personal",
            },
        }
        mem = Memory.from_dict(data)
        assert isinstance(mem, Memory)
        assert mem.action == "went to the store"
        assert isinstance(mem.reference_frame, ReferenceFrame)
        assert mem.reference_frame.goals == ["buy groceries"]

    def test_from_dict_without_reference_frame(self) -> None:
        mem = Memory.from_dict({"action": "hello"})
        assert mem.action == "hello"
        assert mem.reference_frame is None


class TestMemoryProvenance:
    """ADR-017: epistemic provenance schema."""

    def test_defaults(self) -> None:
        prov = MemoryProvenance()
        assert prov.v == 1
        assert prov.source_type == "observed"
        assert prov.source_id is None
        assert prov.confidence is None
        assert prov.evidence_count is None
        assert prov.verified is False

    def test_confidence_bounds_enforced(self) -> None:
        with pytest.raises(ValidationError):
            MemoryProvenance(confidence=1.5)
        with pytest.raises(ValidationError):
            MemoryProvenance(confidence=-0.1)

    def test_evidence_count_must_be_positive(self) -> None:
        with pytest.raises(ValidationError):
            MemoryProvenance(evidence_count=0)

    def test_memory_provenance_defaults_to_none(self) -> None:
        mem = Memory(action="hello")
        assert mem.provenance is None

    def test_round_trip_through_dict(self) -> None:
        mem = Memory(
            action="lidar saw an obstacle",
            provenance=MemoryProvenance(
                source_type="sensor", source_id="lidar-front", confidence=0.85
            ),
        )
        restored = Memory.from_dict(mem.to_dict())
        assert restored.provenance is not None
        assert restored.provenance.source_type == "sensor"
        assert restored.provenance.source_id == "lidar-front"
        assert restored.provenance.confidence == 0.85

    def test_from_dict_ignores_no_provenance(self) -> None:
        mem = Memory.from_dict({"action": "hello"})
        assert mem.to_dict()["provenance"] is None
