"""LLM prompts for the dream worker (ADR-015 Phase 2).

Three jobs:
- NREM gist synthesis — compress a cluster of source memories into one memory
  that still answers the queries they historically answered (query-conditioned,
  extractive-leaning).
- Synthetic query generation — when a cluster has no query history to validate
  against (#adr-review, 2026-07-07: exactly the memories nearest dormancy are
  the ones nobody has searched for), propose plausible queries from the source
  text so the replay gate has something to check the gist against.
- REM relation judgment — decide whether two distant memories share a latent
  relation worth a link.

All three keep the LLM's freedom bounded: gist synthesis must compose from
source text (a fabricated gist becomes the only surviving trace), synthetic
queries must be grounded in stated facts, and relation judgment returns a
single token.
"""

from __future__ import annotations

import re

from ...reference_frame.parse import parse_json_response
from ..topics import validate_gist_text

# "1. query" / "2) query" — the prompt forbids numbering, but models add it
# anyway; the number is formatting, not query text.
_NUMBERED_LINE_RE = re.compile(r"^\d+[.)]\s+")

GIST_SYSTEM = (
    "You consolidate a cluster of an agent's related memories into ONE concise "
    "memory that preserves what they collectively mean. Rules:\n"
    "- Compose ONLY from what the sources state. Do not invent facts, names, "
    "dates, or outcomes not present in them.\n"
    "- The result must still answer the retrieval queries these memories have "
    "answered before (given below). Preserve the entities, goals, and outcomes "
    "those queries depend on.\n"
    "- Prefer the general/durable over the incidental. Drop redundancy.\n"
    "- Write a single declarative memory in the third person, one to three "
    "sentences. Output ONLY that memory text, no preamble."
)


def gist_prompt(source_texts: list[str], historical_queries: list[str]) -> str:
    """Build the NREM gist-synthesis prompt.

    (A ``reverse_causal`` ordering lens — the hippocampal reverse-replay
    analog for credit assignment — was drafted here but never wired up;
    it was removed rather than shipped dead. If ADR-015's reverse-replay
    idea lands, it needs a temporal/causal-ordering detector first.)
    """
    lines = [GIST_SYSTEM, "", "SOURCE MEMORIES:"]
    for i, t in enumerate(source_texts, 1):
        lines.append(f"{i}. {t}")
    if historical_queries:
        lines.append("")
        lines.append("QUERIES THESE MEMORIES HAVE ANSWERED (must still hold):")
        for qtext in historical_queries:
            lines.append(f"- {qtext}")
    lines.append("")
    lines.append("CONSOLIDATED MEMORY:")
    return "\n".join(lines)


SYNTHETIC_QUERY_SYSTEM = (
    "This cluster of memories has no retrieval history to validate a summary "
    "against. Propose realistic search queries a user or agent might plausibly "
    "issue that these memories should answer. Rules:\n"
    "- Base each query only on facts stated in the memories below.\n"
    "- Write short, natural search-style queries (a few words to one sentence).\n"
    "- One query per line. No numbering, no preamble, no commentary.\n"
    "- Produce at most {max_queries} queries."
)


def synthetic_queries_prompt(source_texts: list[str], *, max_queries: int = 3) -> str:
    """Build the gate-fallback prompt: invent plausible queries from source
    text alone, for a cluster with no logged query history (#adr-review,
    2026-07-07)."""
    lines = [
        SYNTHETIC_QUERY_SYSTEM.format(max_queries=max_queries),
        "",
        "SOURCE MEMORIES:",
    ]
    for i, t in enumerate(source_texts, 1):
        lines.append(f"{i}. {t}")
    lines.append("")
    lines.append("QUERIES:")
    return "\n".join(lines)


def parse_synthetic_queries(response: str, *, max_queries: int = 3) -> list[str]:
    """Extract query lines from the LLM response, stripped of bullet/number
    formatting, with preamble noise dropped. Conservative: nothing is invented
    beyond what the model returned.

    These queries feed the replay gate — the sole protection before demotion
    for history-less clusters. A chat-style preamble ("Here are the queries:")
    accepted as a query both wastes a gate check on garbage and, via the
    max_queries cap, displaces a real query — so header-shaped lines
    (colon-terminated) and code fences are filtered BEFORE the cap applies.
    """
    queries = []
    for line in response.splitlines():
        cleaned = line.strip(" \t-*•").strip()
        cleaned = _NUMBERED_LINE_RE.sub("", cleaned)
        if not cleaned or cleaned.startswith("```"):
            continue
        if cleaned.endswith(":"):
            # a colon-terminated line is a header, never a search query
            continue
        queries.append(cleaned)
    return queries[:max_queries]


REM_SYSTEM = (
    "You judge whether two of an agent's memories are related closely enough "
    "that recalling one should help recall the other. Answer with exactly one "
    "word: YES or NO. Say YES only for a real, specific connection (shared "
    "goal, entity, cause, or consequence), not mere topical similarity."
)


def relation_prompt(text_a: str, text_b: str) -> str:
    return (
        f"{REM_SYSTEM}\n\nMEMORY A: {text_a}\nMEMORY B: {text_b}\n\nRELATED (YES/NO):"
    )


# Gemini-style schema, normalized by the local client for OpenAI servers.
# The same shape check used for reference frames and document splits: parse
# JSON, require the field, and reject anything that is not gist text.
TOPIC_GIST_SCHEMA = {
    "type": "OBJECT",
    "properties": {"gist": {"type": "STRING"}},
    "required": ["gist"],
}


def topic_gist_prompt(
    source_texts: list[str], contradictions: list[tuple[str, str]]
) -> str:
    """Prompt for one topic page. Same extractive rules as a dream gist.

    Output is a JSON object so it can be validated before it replaces the
    page. Contradicting sources are listed so the gist is told to keep both
    sides instead of blending them into one confident sentence.
    """
    lines = [
        "You write the current summary of one topic from the memories below. Rules:",
        "- Compose ONLY from what the sources state. Do not invent facts, "
        "names, dates, or outcomes not present in them.",
        "- Prefer the general and durable over the incidental. Drop redundancy.",
        "- If two sources contradict, keep both claims in the summary. Do not "
        "drop either side and do not invent a resolution.",
        "- One to three sentences.",
        '- Respond with ONLY a JSON object {"gist": "..."} and no preamble.',
        "",
        "SOURCE MEMORIES:",
    ]
    for index, source in enumerate(source_texts, 1):
        lines.append(f"{index}. {source}")
    if contradictions:
        lines.append("")
        lines.append("UNRESOLVED CONTRADICTIONS (keep both sides):")
        for left, right in contradictions:
            lines.append(f"- {left}")
            lines.append(f"  CONTRADICTS {right}")
    lines.append("")
    lines.append("JSON:")
    return "\n".join(lines)


def parse_topic_gist(response: str) -> str:
    """Return gist text from a structured model response, or raise.

    Empty text, a non-object, a missing gist, or a non-string gist is
    invalid. Callers keep the current gist when this raises.
    """
    raw = parse_json_response(response)
    gist = raw.get("gist") if isinstance(raw, dict) else None
    if not isinstance(gist, str):
        raise ValueError("gist must be a string")
    return validate_gist_text(gist)


SUPERSESSION_SCHEMA = {
    "type": "OBJECT",
    "properties": {"update": {"type": "BOOLEAN"}},
    "required": ["update"],
}


def supersession_prompt(older: str, newer: str) -> str:
    """Ask whether the newer memory updates the older one about one subject.

    The verdict is JSON so a small model can be schema-constrained. Anything
    other than ``{"update": true}`` is not an update.
    """
    return (
        "Decide whether the newer memory updates or contradicts the older "
        "one about the same subject. Reply with JSON "
        '{"update": true} or {"update": false}.\n'
        "true: the newer statement changes or denies what the older one "
        "says about that subject.\n"
        "false: they are only related, or they are about different facts.\n\n"
        f"OLDER MEMORY:\n{older}\n\n"
        f"NEWER MEMORY:\n{newer}\n\n"
        "JSON:"
    )


def parse_update_verdict(response: str) -> bool:
    """True only for a JSON object whose update field is boolean true."""
    try:
        raw = parse_json_response(response)
    except (ValueError, TypeError):
        return False
    if not isinstance(raw, dict):
        return False
    return raw.get("update") is True


def parse_relation(response: str) -> bool:
    """True iff the model affirmed a relation. Conservative: anything not a
    clear yes is treated as no."""
    token = response.strip().lower()
    return token.startswith("yes")
