"""Generate reference frames from user action text via LLM.

Extraction is pinned but stateless: every LLM call runs at
config.temperature (default 0) and is schema-constrained via structured
output; config.consensus_samples > 1 samples the extraction N times and
keeps the majority RF set. Note that residual variance at temperature 0
is paraphrase-level (same meaning, different words), which pinning cannot
remove — convergence-on-meaning (entity resolution, value normalization)
is tracked as its own line of work. Benchmarks that need frozen
extraction inject a caching LLMClient through the protocol seam; no
caching lives here.
"""

import asyncio
import json
from collections import Counter
from typing import TYPE_CHECKING

from loguru import logger

from .config import (
    DEFAULT_REFERENCE_FRAME_GEN_CONFIG,
    ReferenceFrameGenConfig,
    apply_constraints,
    is_reference_frame_shape,
)
from .markers import annotate_frame
from .parse import parse_json_response
from .prompt import build_prompt
from .response_schema import build_response_schema
from .schemas import ReferenceFrame

if TYPE_CHECKING:
    from ..llm.base import LLMClient

# Default model for reference-frame generation (Gemini 3 Flash Preview)
DEFAULT_RF_MODEL = "gemini-3-flash-preview"

# List-valued RF keys that participate in consensus voting ("field" is the
# single-valued scalar key, handled separately).
_LIST_KEYS = ("goals", "entities", "emotional_valence", "temporal_scope", "constraints")


def raw_dict_to_reference_frame(
    raw: dict,
    config: ReferenceFrameGenConfig = DEFAULT_REFERENCE_FRAME_GEN_CONFIG,
) -> ReferenceFrame:
    """Convert raw LLM response dict to a constrained ReferenceFrame (pure, no I/O)."""
    clamped = apply_constraints(raw, config)
    return ReferenceFrame(**clamped)


def consensus_raw_frames(raws: list[dict]) -> dict:
    """Majority-vote merge of N raw RF samples into one dict (pure, no I/O).

    A list value survives if it appears in a strict majority of samples;
    survivors are ordered by (frequency desc, value asc) so the result is
    independent of sample order. "field" takes the most frequent value with
    an alphabetical tiebreak.
    """
    if not raws:
        return {}
    if len(raws) == 1:
        return raws[0]
    quorum = len(raws) // 2 + 1
    merged: dict = {}
    for key in _LIST_KEYS:
        # Votes are counted casefolded so paraphrase-level case wobble
        # ("AWS"/"aws") converges instead of splitting below quorum; the
        # most frequent original spelling represents the value in the output.
        counts: Counter[str] = Counter()
        spellings: dict[str, Counter[str]] = {}
        for raw in raws:
            values = raw.get(key)
            if not isinstance(values, list):
                continue
            # dedupe within a sample so one sample can't vote twice
            seen: dict[str, str] = {}
            for v in values:
                if v is None or not str(v).strip():
                    continue
                stripped = str(v).strip()
                seen.setdefault(stripped.lower(), stripped)
            for folded, original in seen.items():
                counts[folded] += 1
                spellings.setdefault(folded, Counter())[original] += 1
        kept = [folded for folded, count in counts.items() if count >= quorum]
        kept.sort(key=lambda folded: (-counts[folded], folded))
        merged[key] = [
            min(spellings[folded].items(), key=lambda kv: (-kv[1], kv[0]))[0]
            for folded in kept
        ]
    field_counts: Counter[str] = Counter()
    for raw in raws:
        value = raw.get("field") or raw.get("domain")
        if value is not None and str(value).strip():
            field_counts[str(value).strip().lower()] += 1
    if field_counts:
        merged["field"] = min(field_counts, key=lambda v: (-field_counts[v], v))
    else:
        merged["field"] = None
    return merged


async def generate_reference_frame(
    action: str,
    *,
    llm_client: "LLMClient | None" = None,
    model: str | None = None,
    config: ReferenceFrameGenConfig | None = None,
) -> ReferenceFrame:
    """Generate a ReferenceFrame from the user action text using an LLM.

    If llm_client is not provided, a default client is built via
    create_llm_client — Gemini (requires GEMINI_API_KEY) unless
    PESTO_LLM_PROVIDER / PESTO_LLM_BASE_URL select a local server. On
    any failure (no key, network, parse error), returns an empty
    ReferenceFrame.
    """
    cfg = config or DEFAULT_REFERENCE_FRAME_GEN_CONFIG
    prompt = build_prompt(action, cfg)

    if llm_client is None:
        try:
            from ..llm import create_llm_client

            llm_client = create_llm_client(gemini_model=model or DEFAULT_RF_MODEL)
        except Exception:
            logger.warning("LLM reference-frame client creation failed")
            return ReferenceFrame()

    schema = build_response_schema(cfg)

    async def sample() -> dict | None:
        try:
            response = await llm_client.generate(
                prompt,
                model=model,
                temperature=cfg.temperature,
                response_schema=schema,
            )
        except Exception:
            # Provider errors can echo the prompt; never log their raw text.
            logger.warning("LLM reference-frame generation failed")
            return None
        try:
            raw = parse_json_response(response)
        except (ValueError, json.JSONDecodeError, TypeError):
            logger.warning("Failed to parse LLM response as JSON")
            return None
        if not is_reference_frame_shape(raw):
            logger.warning("Invalid reference-frame response shape; discarding sample")
            return None
        return raw

    if cfg.consensus_samples == 1:
        samples = [await sample()]
    else:
        samples = await asyncio.gather(
            *(sample() for _ in range(cfg.consensus_samples))
        )
    raws = [raw for raw in samples if raw is not None]
    if not raws:
        return ReferenceFrame()

    frame = raw_dict_to_reference_frame(consensus_raw_frames(raws), cfg)
    return ReferenceFrame(**annotate_frame(action, frame.to_dict()))
