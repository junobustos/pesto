"""Unit tests for ReferenceFrame schema."""

from pesto_core.reference_frame import ReferenceFrame


class TestReferenceFrameFromDict:
    """from_dict should be callable as a classmethod (no instance needed)."""

    def test_from_dict_as_classmethod(self) -> None:
        data = {
            "goals": ["learn piano"],
            "entities": ["piano", "teacher"],
            "emotional_valence": ["excited"],
            "temporal_scope": ["present"],
            "field": "personal",
        }
        rf = ReferenceFrame.from_dict(data)
        assert isinstance(rf, ReferenceFrame)
        assert rf.goals == ["learn piano"]
        assert rf.entities == ["piano", "teacher"]
        assert rf.field == "personal"

    def test_from_dict_with_defaults(self) -> None:
        rf = ReferenceFrame.from_dict({})
        assert rf.goals == []
        assert rf.field == ""

    def test_from_dict_returns_correct_subclass(self) -> None:
        """cls(**data) should respect subclasses."""
        rf = ReferenceFrame.from_dict({"field": "work"})
        assert type(rf) is ReferenceFrame


class TestConstraintsDomain:
    """constraints — blockers/limiting facts — is the fifth list domain."""

    def test_constraints_is_last_domain(self) -> None:
        from pesto_core.reference_frame.schemas import DOMAINS

        assert DOMAINS == (
            "goals",
            "entities",
            "emotional_valence",
            "temporal_scope",
            "constraints",
        )

    def test_constraints_defaults_empty(self) -> None:
        assert ReferenceFrame().constraints == []

    def test_constraints_round_trip(self) -> None:
        rf = ReferenceFrame(constraints=["legacy user-settings dependency"])
        again = ReferenceFrame.from_dict(rf.to_dict())
        assert again.constraints == ["legacy user-settings dependency"]
