"""Human report and machine-readable results."""

from __future__ import annotations

import json
from pathlib import Path

from evals.causes import explain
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


def _cause(system: str, failure: dict, case: dict) -> str:
    return explain(system, failure, case)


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
        variance = payload.get("variance") or {}
        cells = []
        for key, _label in columns:
            band = variance.get(key) if isinstance(variance.get(key), dict) else None
            shown = _fmt(metrics.get(key))
            if band:
                shown = f"{shown} [{_fmt(band.get('min'))}–{_fmt(band.get('max'))}]"
            if key == "meets_standard":
                cells.append("PASS" if metrics.get(key) else "FAIL")
            elif key == "cases_passed":
                cells.append(f"{shown}/{metrics.get('cases')}")
            elif key in GATES:
                cells.append(f"{shown} {_gate_mark(key, metrics.get(key))}")
            else:
                cells.append(shown)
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
    settings = results.get("run_settings") or {}
    if settings:
        lines.append("## Run settings")
        lines.append("")
        if settings.get("ollama_context_length") is not None:
            lines.append(
                f"- Ollama context length: {settings['ollama_context_length']}"
            )
        observed = settings.get("ollama_context_length_observed")
        if observed is not None:
            lines.append(f"- Ollama context length observed: {observed}")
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
    lines.append("## Run-to-run flips")
    lines.append("")
    lines.append(
        "A flip passed on some repeats and failed on others. The case table "
        "counts passes over repeats. Failure write-ups use one failing repeat."
    )
    lines.append("")
    any_flip = False
    for name, payload in results["systems"].items():
        flips = (payload.get("variance") or {}).get("flips") or []
        if not flips:
            lines.append(f"- {name}: no case changed pass/fail across repeats.")
            continue
        any_flip = True
        for flip in flips:
            passed = flip.get("passed") or []
            lines.append(
                f"- {name} `{flip['id']}` passed {sum(passed)}/{len(passed)}: {passed}"
            )
    if not any_flip:
        lines.append("")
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
            passes = case.get("repeat_passes")
            if passes and not all(passes) and any(passes):
                mark = f"FLIP {sum(passes)}/{len(passes)}"
            elif passes and not all(passes):
                mark = f"FAIL {sum(passes)}/{len(passes)}"
            elif passes:
                mark = f"PASS {sum(passes)}/{len(passes)}"
            else:
                mark = "PASS" if case["passed"] else "FAIL"
            lines.append(f"| `{case['id']}` | {mark} | {case['concern']} |")
        lines.append("")
        fails = [
            case
            for case in payload["cases"]
            if (
                case.get("repeat_passes") is not None and not all(case["repeat_passes"])
            )
            or (case.get("repeat_passes") is None and not case["passed"])
        ]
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
            passes = case.get("repeat_passes")
            if passes:
                lines.append(
                    "Repeats passed "
                    f"{sum(bool(item) for item in passes)}/{len(passes)}."
                )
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
                lines.append(f"  - likely cause: {_cause(name, failure, case)}")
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
