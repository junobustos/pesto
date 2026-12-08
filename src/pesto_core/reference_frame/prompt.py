"""Prompt building for reference-frame generation.

The frame is shown in the desktop inspector, so the prompt asks a small
local model for words that are actually in the statement. Empty arrays
are the right answer when a slot does not apply. Few-shot examples are
short personal and work sentences of the kind a fresh Space receives.
"""

import json

from .config import ReferenceFrameGenConfig

_FIELD_DEFINITIONS = {
    "work": "job, colleagues, professional projects",
    "personal": "the speaker's own health, home, food, music, or errands",
    "social": "relationships with friends, family, or a partner",
}

# Concrete extractions. Each leaves a slot empty when the sentence does
# not support it. "positive" appears only as a real feeling, never as a goal.
_EXAMPLES: tuple[tuple[str, dict], ...] = (
    (
        "my name is Sam Rivera",
        {
            "goals": [],
            "entities": ["Sam Rivera", "identity"],
            "emotional_valence": [],
            "temporal_scope": [],
            "constraints": [],
            "field": "personal",
        },
    ),
    (
        "I work as a nurse",
        {
            "goals": [],
            "entities": ["nurse", "identity", "job"],
            "emotional_valence": [],
            "temporal_scope": [],
            "constraints": [],
            "field": "work",
        },
    ),
    (
        "my brother is named Theo",
        {
            "goals": [],
            "entities": ["Theo"],
            "emotional_valence": [],
            "temporal_scope": [],
            "constraints": [],
            "field": "social",
        },
    ),
    (
        "Theo went to a jazz show",
        {
            "goals": [],
            "entities": ["Theo", "jazz show"],
            "emotional_valence": [],
            "temporal_scope": ["past"],
            "constraints": [],
            "field": "social",
        },
    ),
    (
        "i love tacos",
        {
            "goals": [],
            "entities": ["tacos"],
            "emotional_valence": ["positive"],
            "temporal_scope": [],
            "constraints": [],
            "field": "personal",
        },
    ),
    (
        "Nora hates oatmeal",
        {
            "goals": [],
            "entities": ["Nora", "oatmeal"],
            "emotional_valence": ["negative"],
            "temporal_scope": [],
            "constraints": [],
            "field": "social",
        },
    ),
    (
        "Blue in Green is my favorite song",
        {
            "goals": [],
            "entities": ["Blue in Green"],
            "emotional_valence": ["positive"],
            "temporal_scope": [],
            "constraints": [],
            "field": "personal",
        },
    ),
    (
        "the hiring freeze is still in effect",
        {
            "goals": [],
            "entities": ["hiring freeze", "job"],
            "emotional_valence": [],
            "temporal_scope": ["present"],
            "constraints": ["hiring freeze"],
            "field": "work",
        },
    ),
    (
        "the hiring freeze has been lifted",
        {
            "goals": [],
            "entities": ["hiring freeze", "job"],
            "emotional_valence": [],
            "temporal_scope": ["past"],
            "constraints": [],
            "field": "work",
        },
    ),
    (
        "what is blocking the release?",
        {
            "goals": [],
            "entities": ["release", "job"],
            "emotional_valence": [],
            "temporal_scope": [],
            "constraints": ["release"],
            "field": "work",
        },
    ),
)


def build_prompt(action: str, config: ReferenceFrameGenConfig) -> str:
    """Ask for JSON matching ReferenceFrame, with empty slots left empty."""
    domains = ", ".join(
        f"{name} ({_FIELD_DEFINITIONS[name]})" if name in _FIELD_DEFINITIONS else name
        for name in config.allowed_domains
    )
    temporal = ", ".join(config.allowed_temporal)
    lines = [
        "Extract a reference frame from the statement below.",
        "Use only words the statement supports. Copy names as written.",
        "Return one JSON object and nothing else. Keys:",
        (
            f"- goals: up to {config.max_goals} real purposes the speaker "
            "states. [] if the statement has no purpose. Do not describe "
            "your task."
        ),
        (
            f"- entities: up to {config.max_entities} people, places, and "
            "things the statement names. List each one, not only the first. "
            "[] if it names none."
        ),
        (
            f"- emotional_valence: up to {config.max_emotional_valence} "
            "feelings the statement actually expresses, such as positive, "
            "fond, or nervous. Love and favorite are feelings about the "
            "thing named in entities. [] if it expresses no feeling."
        ),
        (
            f"- temporal_scope: up to {config.max_temporal_scope} of "
            f"{temporal}, and only when the statement itself places the "
            "fact in time (went is past, still is present, tomorrow or a "
            "weekday that schedules the fact is future). [] when it does not."
        ),
        (
            f"- constraints: up to {config.max_constraints} real limits the "
            "statement names. [] when there is no limit. If the statement "
            "asks what is blocking something, name that blocker."
        ),
        f"- field: one of {domains}.",
        (
            "When the statement is mainly about another named person, "
            "including what that person likes or dislikes, field is social."
        ),
        (
            "Add the entity identity only for a durable fact about the "
            "speaker: their name, age, hometown, occupation, or role. Do "
            "not add identity for a preference, a feeling, a song, a food, "
            "or a fact about someone else. Never add me, you, self, or "
            "speaker."
        ),
        (
            "When field is work, also include the entity job. Do not "
            "include job on a personal or social statement. A limit at a "
            "job or workplace is field work."
        ),
        (
            "Empty arrays are correct. Do not write none, not mentioned, "
            "or instructions such as mention, describe, identify, or "
            "understand."
        ),
        "",
        "Examples:",
    ]
    for text, frame in _EXAMPLES:
        lines.append(f"Statement: {text}")
        lines.append(json.dumps(frame, ensure_ascii=False))
    lines.append("")
    lines.append(f"Statement: {action}")
    return "\n".join(lines)
