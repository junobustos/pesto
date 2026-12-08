"""Parse LLM response into a JSON dict for reference-frame generation."""

import json


def parse_json_response(text: str) -> dict:
    """Extract JSON from LLM response; strip markdown code blocks if present.

    Returns a dict. Raises json.JSONDecodeError if text is not valid JSON.
    Raises ValueError if the parsed value is not a JSON object (dict).
    """
    raw = text.strip()
    if raw.startswith("```"):
        lines = raw.split("\n")
        start = 1
        end = len(lines)
        if lines[-1].strip() == "```":
            end -= 1
        raw = "\n".join(lines[start:end])
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object, got {type(parsed).__name__}")
    return parsed
