"""Turn one failing result into a draft regression case.

    python -m evals.promote_failure evals/reports/2026-12-10.json \
        --system pesto --case stale-launch-date

The stub lands in evals/cases/regressions/ with status "draft". The suite
skips drafts. After you check the gold, set status to "active" and commit.
That is the permanent regression case. The weekly workflow does not commit
stubs by itself; it uploads the report and fails on metric regressions.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from evals.schema import validate_case

ROOT = Path(__file__).resolve().parent
CASES = ROOT / "cases"
REGRESSIONS = CASES / "regressions"


def _original(case_id: str) -> dict | None:
    for path in CASES.rglob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("id") == case_id:
            return data
    return None


def build_stub(results: dict, *, system: str, case_id: str) -> dict:
    payload = results["systems"][system]
    if payload.get("unavailable"):
        raise SystemExit(f"{system} did not run: {payload['unavailable']}")
    row = next((c for c in payload["cases"] if c["id"] == case_id), None)
    if row is None:
        raise SystemExit(f"{case_id} is not in the {system} results")
    if row["passed"]:
        raise SystemExit(f"{system}/{case_id} passed; nothing to promote")
    source = _original(case_id)
    if source is None:
        raise SystemExit(f"no case file with id {case_id}")
    stub = json.loads(json.dumps(source))
    stub["id"] = f"regression-{system}-{case_id}"
    stub["status"] = "draft"
    stub["concern"] = f"Regression of {case_id} on {system}: {source['concern']}"
    stub["observed_failure"] = {
        "system": system,
        "date": results.get("date"),
        "failures": row["failures"],
    }
    stub["why"] = (
        "Promoted from a measured failure. The gold is copied from the "
        f"original case {case_id}. Confirm it still describes the bug, then "
        "set status to active."
    )
    validate_case(stub, path=stub["id"])
    return stub


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Promote a failing result to a draft case"
    )
    parser.add_argument("results")
    parser.add_argument("--system", required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    results = json.loads(Path(args.results).read_text(encoding="utf-8"))
    stub = build_stub(results, system=args.system, case_id=args.case)
    REGRESSIONS.mkdir(parents=True, exist_ok=True)
    dest = Path(args.out) if args.out else REGRESSIONS / f"{stub['id']}.json"
    dest.write_text(json.dumps(stub, indent=2) + "\n", encoding="utf-8")
    print(dest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
