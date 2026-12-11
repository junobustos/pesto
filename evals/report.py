"""Human report and machine-readable results."""

from __future__ import annotations

import json
from pathlib import Path

from evals.metrics import GATES


def _fmt(value) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _gate_mark(name: str, value) -> str:
    if value is None:
        return "n/a"
    op, bound = GATES[name]
    ok = (
        (value >= bound)
        if op == ">="
        else (value <= bound)
        if op == "<="
        else value == bound
    )
    return "PASS" if ok else "FAIL"


PESTO_CAUSE = {
    "miss": (
        "The gold phrase never entered the top 5. Ranking is "
        "activation_retrieval._rank_candidates (domain votes, capped gist "
        "vote, salience, link bonus). The trace query_rf is the frame the "
        "query extractor produced in reference_frame/logic.py."
    ),
    "contamination": (
        "A forbidden phrase is in the top 5. Check trace text_scores and "
        "link_neighbors: whole-text similarity or a link bonus kept the "
        "wrong memory (activation_retrieval.py, links.py)."
    ),
    "supersession": (
        "The older wording is still in the top 5 after dream. Supersession "
        "pairs come from consolidation/supersede.py (exact subject-tag "
        "overlap, not a span) and the model verdict in dreamer._run_supersession. "
        "identity and job are generic tags and do not qualify."
    ),
    "archive": (
        "The older row is still live. Dream did not soft-archive it. See "
        "consolidation/dreamer.py _run_supersession and candidate_pairs. A "
        "pinned row is left live on purpose."
    ),
    "pin": (
        "Dream archived a row this case requires to stay. Pins are "
        "actions.pinned_at via set_memory_pinned. dreamer._run_supersession "
        "should report supersessions_pinned and leave the row in search."
    ),
    "link_fp": (
        "An action_links edge exists that the gold forbids. Edges are written "
        "in _postgres_memory.add_memory when links.shares_any_tag matches, and "
        "REM may add two-hop edges in dreamer._run_rem. Feeling and time are "
        "not in LINKING_DOMAINS. markers.py should strip you/me/self and should "
        "not treat a feeling as identity."
    ),
    "link_fn": (
        "A required edge is missing. The extractor did not put a shared goal, "
        "entity, or constraint on both frames (reference_frame/logic.py), and "
        "markers.py did not add identity or job. pairs_from_shared_tags then "
        "had nothing to join."
    ),
    "leakage": (
        "A memory from another scope was returned. Private search filters "
        "agent_id and namespace_id IS NULL in activate_by_domain. Namespace "
        "search does not re-check grants; pesto_server/access.py does that "
        "before retrieval. This run calls that same check."
    ),
    "attribution": (
        "The top hit's source_agent_id is not the author the question asked "
        "for. That field is the writing agent on the action row. A gist can "
        "be stored under the dream agent instead."
    ),
    "abstention": (
        "Search returned neighbors for a question the corpus does not answer. "
        "retrieve_by_activation has no score floor, so the nearest memory is "
        "always eligible."
    ),
    "race": (
        "Concurrent adds through two MemoryBase queues into one store raised "
        "or dropped the fact. The write path is short_term_memory plus "
        "_postgres_memory.add_memory."
    ),
    "error": "The case raised before scoring. The traceback is the actual result.",
}


def _cause(system: str, kind: str) -> str:
    if system != "pesto":
        return (
            "Not a Pesto failure. The hit texts are the whole observation for "
            "this baseline."
        )
    return PESTO_CAUSE.get(kind, "See the retrieved texts and the trace.")


def _table(systems: dict) -> list[str]:
    columns = [
        ("recall_at_5", "Recall@5"),
        ("precision_at_5", "P@5"),
        ("hit_at_1", "Hit@1"),
        ("contamination_at_5", "Contam@5"),
        ("link_precision", "Link P"),
        ("link_recall", "Link R"),
        ("supersession", "Super"),
        ("archive", "Archive"),
        ("live_retention", "Live"),
        ("leakage_events", "Leaks"),
        ("attribution", "Attr"),
        ("abstention", "Abstain"),
        ("race", "Race"),
        ("search_p50_s", "p50 s"),
        ("search_p95_s", "p95 s"),
        ("cases_passed", "Cases"),
        ("meets_standard", "Standard"),
    ]
    header = "| System | " + " | ".join(label for _, label in columns) + " |"
    rule = "|" + "---|" * (len(columns) + 1)
    lines = [header, rule]
    for name, payload in systems.items():
        if payload.get("unavailable"):
            lines.append(f"| {name} | unavailable: {payload['unavailable']} |")
            continue
        metrics = payload["metrics"]
        cells = []
        for key, _label in columns:
            if key == "meets_standard":
                cells.append("PASS" if metrics.get(key) else "FAIL")
            elif key == "cases_passed":
                cells.append(f"{metrics.get('cases_passed')}/{metrics.get('cases')}")
            elif key in GATES:
                cells.append(
                    f"{_fmt(metrics.get(key))} {_gate_mark(key, metrics.get(key))}"
                )
            else:
                cells.append(_fmt(metrics.get(key)))
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    return lines


def render_markdown(results: dict) -> str:
    lines = [
        f"# Memory evaluation {results['date']}",
        "",
        "Measurement only. Pesto's product code was not changed to move these numbers.",
        "",
        "## Hardware and model",
        "",
    ]
    hw = results["hardware"]
    lines.append(
        f"- CPU: {hw.get('cpu')} ({hw.get('cores')} cores), "
        f"RAM {hw.get('ram_gb')} GiB, GPU: {hw.get('gpu')}"
    )
    lines.append(
        f"- LLM: `{hw.get('llm_model')}` at `{hw.get('llm_base_url')}` "
        f"digest `{hw.get('llm_digest')}`"
    )
    lines.append(
        f"- Embedder: `{hw.get('embedder')}` revision `{hw.get('embedder_revision')}`"
    )
    lines.append(f"- Python {hw.get('python')} on {hw.get('platform')}")
    lines.append("")
    for name, payload in results["systems"].items():
        config = payload.get("configuration")
        if not config:
            continue
        lines.append(f"## {name} configuration")
        lines.append("")
        for key, value in config.items():
            lines.append(f"- {key}: {value}")
        lines.append("")
    lines.append("## Scores")
    lines.append("")
    lines.append(
        "A cell is the measured value and whether it clears the gate in "
        "`evals/STANDARD.md`. `n/a` means that system does not implement the "
        "mechanism (no link graph, or no soft-archive). It is not a pass."
    )
    lines.append("")
    lines.extend(_table(results["systems"]))
    lines.append("")
    if results.get("regressions"):
        lines.append("## Regressions against baseline")
        lines.append("")
        for row in results["regressions"]:
            lines.append(f"- {row}")
        lines.append("")
    lines.append("## Cases")
    lines.append("")
    for name, payload in results["systems"].items():
        if payload.get("unavailable"):
            lines.append(f"### {name}")
            lines.append("")
            lines.append(f"Unavailable. {payload['unavailable']}")
            lines.append("")
            continue
        lines.append(f"### {name}")
        lines.append("")
        lines.append("| Case | Result | Concern |")
        lines.append("|---|---|---|")
        for case in payload["cases"]:
            mark = "PASS" if case["passed"] else "FAIL"
            lines.append(f"| `{case['id']}` | {mark} | {case['concern']} |")
        lines.append("")
        fails = [c for c in payload["cases"] if not c["passed"]]
        if not fails:
            lines.append("No failing cases.")
            lines.append("")
            continue
        lines.append("#### Failures")
        lines.append("")
        for case in fails:
            lines.append(f"##### `{case['id']}`")
            lines.append("")
            lines.append(f"Concern: {case['concern']} ({case['source']})")
            lines.append("")
            for failure in case["failures"]:
                kind = failure.get("kind")
                lines.append(
                    f"- **{kind}**"
                    + (f" query `{failure['query']}`" if failure.get("query") else "")
                )
                lines.append(f"  - expected: `{failure.get('expected')}`")
                lines.append(f"  - actual: `{failure.get('actual')}`")
                if failure.get("detail"):
                    lines.append(f"  - why this was the gold: {failure['detail']}")
                lines.append(f"  - likely cause: {_cause(name, kind)}")
            for query in case["queries"]:
                if not query["failures"] and not query.get("trace"):
                    continue
                lines.append(
                    f"- retrieved for `{query['id']}`: "
                    + ", ".join(
                        f"id={hit.get('native_id')} agent={hit.get('agent')} "
                        f"text={hit.get('text')!r}"
                        for hit in query["hits"]
                    )
                )
                if query.get("trace"):
                    lines.append(
                        f"  - trace: `{json.dumps(query['trace'], default=str)[:2000]}`"
                    )
                if query.get("unguarded_hit_count") is not None:
                    lines.append(
                        "  - unguarded store hit count (diagnostic, not the score): "
                        f"{query['unguarded_hit_count']}"
                    )
            if case.get("dream"):
                lines.append(
                    f"- dream report: `{json.dumps(case['dream'], default=str)[:2000]}`"
                )
            if case.get("relations"):
                lines.append(f"- memory_relations: `{case['relations']}`")
            lines.append("")
    lines.append("## What did not run")
    lines.append("")
    notes = results.get("notes") or []
    if not notes and not any(p.get("unavailable") for p in results["systems"].values()):
        lines.append("Every requested system ran.")
    else:
        for note in notes:
            lines.append(f"- {note}")
        for name, payload in results["systems"].items():
            if payload.get("unavailable"):
                lines.append(f"- {name}: {payload['unavailable']}")
    lines.append("")
    return "\n".join(lines)


def write_results(path: Path, results: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2, default=str) + "\n", encoding="utf-8")
    md = path.with_suffix(".md")
    md.write_text(render_markdown(results), encoding="utf-8")
