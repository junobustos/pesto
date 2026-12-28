"""Run the memory suite.

    python -m evals.run --systems pesto,mem0,wiki,columns

Postgres (DATABASE_URL) and a local OpenAI-compatible model
(PESTO_LLM_BASE_URL, PESTO_LLM_MODEL) must be reachable. If the `ollama`
binary is installed and the server is down, this starts it and pulls the
configured model. It does not install Postgres.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import time
import urllib.request
from datetime import date
from pathlib import Path

from evals.hardware import collect as collect_hardware
from evals.metrics import aggregate, meets_standard, regressions, score_case
from evals.ollama_context import (
    Mem0ContextError,
    abort_if_invalid,
    loaded_context,
    pin_server_context,
    run_settings,
)
from evals.report import write_results
from evals.schema import load_cases
from evals.systems.base import SystemUnavailableError

ROOT = Path(__file__).resolve().parent
REPORTS = ROOT / "reports"
BASELINE = ROOT / "baseline.json"
PARTIAL = Path("/tmp/pesto-eval-partial.json")


def _baseline_path(args) -> Path:
    raw = getattr(args, "baseline", None)
    if raw:
        return Path(raw)
    return BASELINE


def _report_path(day: str, model: str) -> Path:
    """3b keeps the dated name CI uploads. Any other model gets its own file."""
    if model in {"", "qwen2.5:3b"}:
        return REPORTS / f"{day}.json"
    safe = model.replace(":", "-").replace("/", "-")
    return REPORTS / f"{day}-{safe}.json"


def _ollama_up() -> bool:
    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:11434/api/tags", timeout=2
        ) as resp:
            return resp.status == 200
    except Exception:
        return False


def observed_context(model: str) -> int | None:
    return loaded_context(model)


def _invalid_result(system, exc: Mem0ContextError) -> dict:
    return {
        "unavailable": str(exc),
        "invalid": True,
        "cases": [],
        "configuration": getattr(system, "configuration", None),
    }


def ensure_ollama(model: str) -> str | None:
    """Start a local Ollama and pull `model` when the binary exists.

    Returns an error string when the model server is not usable.
    The server this process starts inherits OLLAMA_CONTEXT_LENGTH=16384.
    """
    pin_server_context()
    if not os.environ.get("PESTO_LLM_BASE_URL"):
        os.environ["PESTO_LLM_BASE_URL"] = "http://127.0.0.1:11434/v1"
    if not os.environ.get("PESTO_LLM_MODEL"):
        os.environ["PESTO_LLM_MODEL"] = model
    os.environ.setdefault("PESTO_LLM_PROVIDER", "local")
    os.environ.setdefault("PESTO_LLM_TIMEOUT", "180")
    if _ollama_up():
        _pull_if_missing(model)
        return None
    binary = shutil.which("ollama")
    if not binary:
        return (
            "Ollama is not running and the ollama binary is not installed. "
            "No model-backed system was scored."
        )
    subprocess.Popen(
        [binary, "serve"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(30):
        if _ollama_up():
            break
        time.sleep(1)
    else:
        return "Started `ollama serve` but 127.0.0.1:11434 did not answer."
    _pull_if_missing(model)
    return None


def _pull_if_missing(model: str) -> None:
    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:11434/api/tags", timeout=5
        ) as resp:
            data = json.loads(resp.read().decode())
    except Exception:
        return
    names = {row.get("name") or row.get("model") for row in data.get("models") or []}
    if model in names or f"{model}:latest" in names:
        return
    binary = shutil.which("ollama")
    if binary:
        subprocess.check_call([binary, "pull", model])


def _build(name: str, embedder):
    if name == "pesto":
        from evals.systems.pesto import PestoSystem

        return PestoSystem()
    if name == "mem0":
        from evals.systems.mem0_sys import Mem0System

        return Mem0System()
    if name == "wiki":
        from evals.systems.wiki import WikiSystem

        return WikiSystem()
    if name == "columns":
        from evals.systems.columns import ColumnsSystem

        return ColumnsSystem(embedder=embedder)
    raise SystemExit(f"unknown system {name}")


async def _score_cases(
    system, cases: list[dict], repeat: int, repeats: int
) -> list[dict]:
    scored = []
    for index, case in enumerate(cases, start=1):
        print(
            f"[{system.name}] repeat {repeat}/{repeats} "
            f"{index}/{len(cases)} {case['id']}",
            flush=True,
        )
        try:
            raw = await system.run_case(case)
        except Mem0ContextError:
            raise
        except Exception as exc:
            raw = {
                "queries": [],
                "links": [],
                "archived": [],
                "relations": [],
                "dream": None,
                "stored": [],
                "write_error": f"{type(exc).__name__}: {exc}",
            }
        by_id = (
            {
                case["queries"][i]["id"]: raw["queries"][i]
                for i in range(len(raw["queries"]))
            }
            if raw["queries"]
            else {}
        )
        ordered = []
        for query in case["queries"]:
            got = by_id.get(query["id"]) or {
                "hits": [],
                "latency_s": None,
                "access_denied": None,
            }
            ordered.append({"id": query["id"], **got})
        row = score_case(
            case,
            ordered,
            links=raw.get("links"),
            archived=raw.get("archived"),
            supports_archive=system.supports_archive,
            supports_links=system.supports_links,
            write_error=raw.get("write_error"),
        )
        row["dream"] = raw.get("dream")
        row["relations"] = raw.get("relations")
        row["stored"] = raw.get("stored") or []
        scored.append(row)
        PARTIAL.write_text(
            json.dumps(
                {
                    "system": system.name,
                    "repeat": repeat,
                    "done": [item["id"] for item in scored],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    return scored


def _combine(system, runs: list[dict]) -> dict:
    """Mean metrics across repeats, plus which cases flip pass/fail."""
    keys = [
        key
        for key in runs[0]["metrics"]
        if key not in {"meets_standard", "cases", "queries"}
    ]
    metrics = {
        "cases": runs[0]["metrics"].get("cases"),
        "queries": runs[0]["metrics"].get("queries"),
    }
    variance: dict = {"repeats": len(runs)}
    for key in keys:
        nums = [
            run["metrics"].get(key)
            for run in runs
            if isinstance(run["metrics"].get(key), (int, float))
            and not isinstance(run["metrics"].get(key), bool)
        ]
        if not nums:
            metrics[key] = None
            continue
        metrics[key] = sum(nums) / len(nums)
        variance[key] = {"mean": metrics[key], "min": min(nums), "max": max(nums)}
    metrics["meets_standard"] = meets_standard(metrics)
    exemplars = []
    flips = []
    for index in range(len(runs[0]["cases"])):
        versions = [run["cases"][index] for run in runs]
        passes = [bool(version["passed"]) for version in versions]
        exemplar = next(
            (version for version in versions if not version["passed"]), versions[0]
        )
        row = dict(exemplar)
        row["repeat_passes"] = passes
        exemplars.append(row)
        if any(passes) and not all(passes):
            flips.append({"id": row["id"], "passed": passes})
    variance["flips"] = flips
    return {
        "metrics": metrics,
        "variance": variance,
        "cases": exemplars,
        "unavailable": None,
        "configuration": getattr(system, "configuration", None),
    }


async def _run_system(system, cases: list[dict], repeats: int) -> dict:
    try:
        await system.setup()
    except Mem0ContextError as exc:
        return _invalid_result(system, exc)
    except SystemUnavailableError as exc:
        return {"unavailable": str(exc), "cases": []}
    except Exception as exc:
        return {
            "unavailable": f"setup raised {type(exc).__name__}: {exc}",
            "cases": [],
        }
    runs = []
    try:
        for repeat in range(1, repeats + 1):
            scored = await _score_cases(system, cases, repeat, repeats)
            runs.append(
                {
                    "metrics": aggregate(
                        scored,
                        supports_links=system.supports_links,
                        supports_archive=system.supports_archive,
                    ),
                    "cases": scored,
                }
            )
    except Mem0ContextError as exc:
        return _invalid_result(system, exc)
    finally:
        await system.aclose()
    return _combine(system, runs)


async def _async_main(args) -> dict:
    from loguru import logger

    logger.remove()
    logger.add(lambda msg: None, level="ERROR")
    names = [part.strip() for part in args.systems.split(",") if part.strip()]
    wanted = set(args.cases.split(",")) if args.cases else None
    cases = load_cases(ids=wanted)
    if not cases:
        raise SystemExit("no cases matched")
    if args.repeats < 1:
        raise SystemExit("--repeats must be at least 1")
    model = args.model or os.environ.get("PESTO_LLM_MODEL") or "qwen2.5:3b"
    note = ensure_ollama(model)
    notes = [note] if note else []
    notes.append(
        "abstain-unknown-sibling renamed the fictional sibling from Pico to "
        "Tavo. The gold list is still empty; no gold label changed."
    )
    notes.append(
        f"Each system ran {args.repeats} time(s). Tables show the mean, "
        "with min-max in brackets. FLIP marks a case that passed some repeats "
        "and failed others."
    )
    embedder = None
    if "columns" in names or "pesto" in names:
        from pesto_core.embed.local_client import LocalEmbedder

        embedder = LocalEmbedder()
    systems = {}
    for name in names:
        system = _build(name, embedder)
        systems[name] = await _run_system(system, cases, args.repeats)
    hardware = collect_hardware()
    regression_rows = []
    baseline = None
    baseline_path = _baseline_path(args)
    if baseline_path.is_file() and not args.write_baseline:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        for name, payload in systems.items():
            if payload.get("unavailable"):
                if name in (baseline.get("systems") or {}):
                    regression_rows.append(
                        f"{name}: baseline existed but this run did not start"
                    )
                continue
            regression_rows.extend(
                regressions(payload["metrics"], baseline, system=name)
            )
    results = {
        "date": date.today().isoformat(),
        "hardware": hardware,
        "run_settings": run_settings(
            observed=observed_context(hardware.get("llm_model") or "")
        ),
        "systems": systems,
        "notes": notes,
        "regressions": regression_rows,
        "standard": "evals/STANDARD.md",
    }
    report_path = _report_path(results["date"], hardware.get("llm_model") or "")
    write_results(report_path, results)
    if args.write_baseline:
        payload = {
            "date": results["date"],
            "model": hardware.get("llm_model"),
            "embedder": hardware.get("embedder"),
            "llm_digest": hardware.get("llm_digest"),
            "systems": {
                name: data["metrics"]
                for name, data in systems.items()
                if data.get("metrics")
            },
        }
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {report_path} and {report_path.with_suffix('.md')}", flush=True)
    abort_if_invalid(systems)
    if args.fail_on_regression and regression_rows:
        print("REGRESSIONS:", flush=True)
        for row in regression_rows:
            print(f"  {row}", flush=True)
        raise SystemExit(1)
    missing_baseline = not baseline_path.is_file() and not args.write_baseline
    if args.fail_on_regression and missing_baseline:
        print(
            f"REGRESSION CHECK SKIPPED: {baseline_path} is missing",
            flush=True,
        )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Pesto memory evaluation")
    parser.add_argument(
        "--systems",
        default="pesto,mem0,wiki,columns",
        help="Comma-separated: pesto, mem0, wiki, columns",
    )
    parser.add_argument("--cases", default="", help="Comma-separated case ids")
    parser.add_argument("--model", default="qwen2.5:3b")
    parser.add_argument(
        "--repeats",
        type=int,
        default=3,
        help="Independent runs per system. The report uses the mean.",
    )
    parser.add_argument(
        "--baseline",
        default=str(BASELINE),
        help="Local baseline JSON. Not committed. Default: evals/baseline.json",
    )
    parser.add_argument(
        "--write-baseline",
        action="store_true",
        help="Write the --baseline file from this run",
    )
    parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="Exit 1 when a gated metric regresses past the local baseline",
    )
    args = parser.parse_args(argv)
    try:
        asyncio.run(_async_main(args))
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
