from pydantic import BaseModel, Field

from ..reference_frame import ReferenceFrame

# Suggested source_type vocabulary (ADR-017). Deliberately not enforced as an
# enum: the provenance payload is open/versioned so new epistemic categories
# don't require a schema change.
SOURCE_TYPES = ("observed", "told", "sensor", "inferred", "derived", "imported")


class MemoryProvenance(BaseModel):
    """Epistemic provenance: how a memory came to be believed (ADR-017).

    A caller-asserted claim recorded at write time — the fourth provenance
    axis, distinct from ingest channel (add_events.source), authorship
    (actions.agent_id), and derivation lineage (memory_derivations).

    confidence and evidence_count are two languages for the same claim:
    an explicitly asserted trust level vs. an amount of corroborating
    evidence resolved via c = n/(n + EVIDENCE_K) at read time
    (long_term.salience.effective_confidence). Explicit confidence wins
    when both are set; both absent is numerically neutral.
    """

    v: int = 1  # payload version (forward-compat marker)
    source_type: str = "observed"
    source_id: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    evidence_count: int | None = Field(default=None, ge=1)
    verified: bool = False  # belief-revision stub; no scoring effect in v1


class Memory(BaseModel):
    action: str
    reference_frame: ReferenceFrame | None = None
    provenance: MemoryProvenance | None = None

    def to_dict(self):
        return self.model_dump()

    @classmethod
    def from_dict(cls, data: dict):
        return cls(**data)
