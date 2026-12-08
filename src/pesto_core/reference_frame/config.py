"""Config and constraint logic for reference-frame generation."""

from dataclasses import dataclass

from .sanitize import sanitize_values


@dataclass(frozen=True)
class ReferenceFrameGenConfig:
    """Constraints for LLM-generated reference frames."""

    max_goals: int = 3
    max_entities: int = 5
    max_emotional_valence: int = 2
    max_temporal_scope: int = 2
    max_constraints: int = 3
    allowed_domains: tuple[str, ...] = ("work", "personal", "social")
    allowed_temporal: tuple[str, ...] = ("past", "present", "future")
    default_domain: str = ""
    # Determinism controls: temperature 0 pins sampling; consensus_samples > 1
    # samples the extraction N times and keeps the majority RF set (fallback
    # for residual wobble at temperature 0).
    temperature: float = 0.0
    consensus_samples: int = 1

    def __post_init__(self) -> None:
        if self.default_domain and self.default_domain not in self.allowed_domains:
            raise ValueError(
                "default_domain must be in allowed_domains or empty, "
                f"got {self.default_domain!r}"
            )
        if self.consensus_samples < 1:
            raise ValueError(
                f"consensus_samples must be >= 1, got {self.consensus_samples}"
            )


DEFAULT_REFERENCE_FRAME_GEN_CONFIG = ReferenceFrameGenConfig()


def is_reference_frame_shape(raw: object) -> bool:
    """Validate model output before coercion, allowing partial and legacy frames."""
    if not isinstance(raw, dict):
        return False
    return all(
        isinstance(raw[key], list) and all(isinstance(item, str) for item in raw[key])
        for key in (
            "goals",
            "entities",
            "emotional_valence",
            "temporal_scope",
            "constraints",
        )
        if key in raw
    ) and all(isinstance(raw[key], str) for key in ("field", "domain") if key in raw)


def _ensure_list(value: list | None, max_len: int, *, linking: bool) -> list:
    if value is None or not isinstance(value, list):
        return []
    cleaned = [
        str(item).strip() for item in value if item is not None and str(item).strip()
    ]
    return sanitize_values(cleaned, linking=linking)[:max_len]


def _normalize_domain(
    value: str | None,
    allowed: tuple[str, ...],
    default: str,
) -> str:
    if value is None or not str(value).strip():
        return default
    raw = str(value).strip().lower()
    if raw in allowed:
        return raw
    return default


def apply_constraints(
    raw: dict,
    config: ReferenceFrameGenConfig = DEFAULT_REFERENCE_FRAME_GEN_CONFIG,
) -> dict:
    """Enforce schema bounds: truncate lists, normalize domain, filter temporal."""
    goals = _ensure_list(raw.get("goals"), config.max_goals, linking=True)
    entities = _ensure_list(raw.get("entities"), config.max_entities, linking=True)
    emotional_valence = _ensure_list(
        raw.get("emotional_valence"),
        config.max_emotional_valence,
        linking=False,
    )
    constraints = _ensure_list(
        raw.get("constraints"), config.max_constraints, linking=True
    )
    raw_temporal = raw.get("temporal_scope")
    if not isinstance(raw_temporal, list):
        temporal_scope = []
    else:
        allowed_set = set(config.allowed_temporal)
        temporal_scope = [
            str(x).strip().lower()
            for x in raw_temporal
            if x is not None and str(x).strip().lower() in allowed_set
        ][: config.max_temporal_scope]
    field_value = _normalize_domain(
        raw.get("field") or raw.get("domain"),  # accept legacy "domain" from LLM
        config.allowed_domains,
        config.default_domain,
    )
    return {
        "goals": goals,
        "entities": entities,
        "emotional_valence": emotional_valence,
        "temporal_scope": temporal_scope,
        "constraints": constraints,
        "field": field_value,
    }
