"""Load and validate case files. Invalid gold fails before any system runs."""

from __future__ import annotations

import json
from pathlib import Path

CASE_ROOT = Path(__file__).resolve().parent / "cases"

METRICS = frozenset(
    {
        "recall",
        "precision",
        "supersession",
        "leakage",
        "attribution",
        "latency",
        "abstention",
        "race",
        "links",
        "archive",
    }
)

WHY_MIN = 30


class CaseError(ValueError):
    pass


def _need(obj: dict, key: str, where: str) -> None:
    if key not in obj or obj[key] in (None, "", []):
        if key in {"gold", "must_not", "goals"}:
            if key not in obj:
                raise CaseError(f"{where} missing {key}")
            return
        raise CaseError(f"{where} missing {key}")


def _why(text: object, where: str) -> None:
    if not isinstance(text, str) or len(text.strip()) < WHY_MIN:
        raise CaseError(f"{where} needs a why of at least {WHY_MIN} characters")


def validate_case(case: dict, *, path: str = "<case>") -> dict:
    """Return the case if it matches the file contract. Otherwise raise."""
    where = path
    if not isinstance(case, dict):
        raise CaseError(f"{where} is not an object")
    for key in ("id", "concern", "source", "scenario", "writes", "queries"):
        _need(case, key, where)
    if not str(case["source"]).startswith("http"):
        raise CaseError(f"{where} source must be an http(s) URL")
    _why(case.get("why") or case.get("scenario"), f"{where} scenario")
    if "why" not in case:
        case = dict(case)
        case["why"] = case["scenario"]
    spaces = {s["name"]: s for s in case.get("spaces") or []}
    if "only-you" not in spaces:
        spaces["only-you"] = {"name": "only-you", "kind": "private"}
    writes = case["writes"]
    if not writes:
        raise CaseError(f"{where} has no writes")
    ids = []
    by_id = {}
    for write in writes:
        wid = write.get("local_id")
        if not wid or wid in by_id:
            raise CaseError(f"{where} duplicate or empty write id {wid!r}")
        for key in ("agent", "space", "text", "match"):
            _need(write, key, f"{where} write {wid}")
        if write["space"] not in spaces and write["space"] != "only-you":
            raise CaseError(f"{where} write {wid} uses unknown space")
        if write["match"].casefold() not in write["text"].casefold():
            raise CaseError(f"{where} write {wid} match is not in the text")
        ids.append(wid)
        by_id[wid] = write
    for query in case["queries"]:
        qid = query.get("id") or "?"
        qwhere = f"{where} query {qid}"
        for key in (
            "id",
            "agent",
            "space",
            "text",
            "gold",
            "must_not",
            "why",
            "metrics",
        ):
            if key not in query:
                raise CaseError(f"{qwhere} missing {key}")
        _why(query["why"], qwhere)
        unknown = set(query["metrics"]) - METRICS
        if unknown or not query["metrics"]:
            raise CaseError(f"{qwhere} has bad metrics {query['metrics']!r}")
        for wid in list(query["gold"]) + list(query["must_not"]):
            if wid not in by_id:
                raise CaseError(f"{qwhere} unknown write {wid}")
        if query.get("abstention") and query["gold"]:
            raise CaseError(f"{qwhere} abstention queries have empty gold")
        if query.get("gold_agent") and "attribution" not in query["metrics"]:
            raise CaseError(f"{qwhere} gold_agent requires the attribution metric")
        for bad in query["must_not"]:
            phrase = by_id[bad]["match"].casefold()
            for good in query["gold"]:
                if phrase in by_id[good]["text"].casefold():
                    raise CaseError(
                        f"{qwhere} must_not phrase {phrase!r} appears in gold "
                        f"write {good}, so a correct hit would look stale"
                    )
    if "links" in case:
        seen: set[tuple[str, str]] = set()
        for bucket in ("must", "must_not"):
            if bucket not in case["links"]:
                raise CaseError(f"{where} links missing {bucket}")
            for edge in case["links"][bucket]:
                _why(edge.get("why"), f"{where} link {edge}")
                pair = tuple(sorted((edge["a"], edge["b"])))
                if pair[0] == pair[1] or pair[0] not in by_id or pair[1] not in by_id:
                    raise CaseError(f"{where} bad link {edge}")
                if pair in seen:
                    raise CaseError(f"{where} link {pair} labeled twice")
                seen.add(pair)
        expected = {
            tuple(sorted((a, b))) for i, a in enumerate(ids) for b in ids[i + 1 :]
        }
        if seen != expected:
            missing = expected - seen
            extra = seen - expected
            raise CaseError(
                f"{where} link labels incomplete missing={missing} extra={extra}"
            )
    for pair in case.get("supersession") or []:
        for key in ("newer", "older", "query", "why"):
            _need(pair, key, f"{where} supersession")
        _why(pair["why"], f"{where} supersession")
        if pair["newer"] not in by_id or pair["older"] not in by_id:
            raise CaseError(f"{where} supersession names an unknown write")
        qids = {q["id"] for q in case["queries"]}
        if pair["query"] not in qids:
            raise CaseError(f"{where} supersession query {pair['query']} missing")
    for key in ("expect_archived", "expect_live"):
        for wid in case.get(key) or []:
            if wid not in by_id:
                raise CaseError(f"{where} {key} unknown write {wid}")
    return case


def load_cases(root: Path | None = None, *, ids: set[str] | None = None) -> list[dict]:
    """Load active cases. Drafts in regressions/ are skipped until promoted."""
    folder = root or CASE_ROOT
    found: list[dict] = []
    paths = sorted(folder.rglob("*.json"))
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("status") == "draft":
            continue
        case = validate_case(data, path=str(path.relative_to(folder.parent)))
        if ids and case["id"] not in ids:
            continue
        case["_path"] = str(path)
        found.append(case)
    seen: set[str] = set()
    for case in found:
        if case["id"] in seen:
            raise CaseError(f"duplicate case id {case['id']}")
        seen.add(case["id"])
    return found
