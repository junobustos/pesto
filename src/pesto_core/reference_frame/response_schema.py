"""Gemini structured-output schema for reference-frame extraction.

Mirrors the constraints in ReferenceFrameGenConfig so the model is
schema-constrained at generation time instead of relying on prompt
instructions plus post-hoc clamping alone.
"""

from .config import ReferenceFrameGenConfig


def build_response_schema(config: ReferenceFrameGenConfig) -> dict:
    """Build the response schema dict for the LLM structured-output call."""
    return {
        "type": "OBJECT",
        "properties": {
            "goals": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "maxItems": config.max_goals,
            },
            "entities": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "maxItems": config.max_entities,
            },
            "emotional_valence": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "maxItems": config.max_emotional_valence,
            },
            "temporal_scope": {
                "type": "ARRAY",
                "items": {"type": "STRING", "enum": list(config.allowed_temporal)},
                "maxItems": config.max_temporal_scope,
            },
            "constraints": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "maxItems": config.max_constraints,
            },
            "field": {"type": "STRING", "enum": list(config.allowed_domains)},
        },
        "required": [
            "goals",
            "entities",
            "emotional_valence",
            "temporal_scope",
            "constraints",
            "field",
        ],
    }
