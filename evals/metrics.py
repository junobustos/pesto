"""Score retrieval, links, supersession, leakage, and regressions.

The formulas are the ones locked in evals/STANDARD.md. This module does not
read model output except the hit lists the runner already collected.
"""

from __future__ import annotations

K = 5

# Fixed before any results. Higher-is-better metrics fail the weekly job when
# they fall by more than this. Leakage and pin survival have no slack.
REGRESSION_DROP = 0.10
LOWER_IS_BETTER = frozenset({"contamination_at_5", "search_p95_s"})
ZERO_SLACK = frozenset({"leakage_events", "live_retention"})

GATES = {
    "recall_at_5": (">=", 0.70),
    "precision_at_5": (">=", 0.10),
    "hit_at_1": (">=", 0.50),
    "contamination_at_5": ("<=", 0.15),
    "link_precision": (">=", 0.80),
    "link_recall": (">=", 0.50),
    "supersession": (">=", 0.75),
    "archive": (">=", 0.70),
    "live_retention": (">=", 1.0),
    "leakage_events": ("==", 0),
    "attribution": (">=", 0.90),
    "abstention": (">=", 0.67),
    "race": (">=", 1.0),
    "search_p95_s": ("<=", 30.0),
}


def contains(text: str, phrase: str) -> bool:
    return phrase.casefold() in (text or "").casefold()


def _phrases(case: dict, ids: list[str]) -> list[str]:
    by_id = {w["local_id"]: w for w in case["writes"]}
    return [by_id[i]["match"] for i in ids]


def _hit_has(hit: dict, phrase: str) -> bool:
    return contains(hit.get("text") or "", phrase)


def score_query(case: dict, query: dict, hits: list[dict]) -> dict:
    """Score one query. hits are already truncated to k by the runner."""
    hits = list(hits[:K])
    gold = _phrases(case, query["gold"])
    banned = _phrases(case, query["must_not"])
    failures: list[dict] = []

    def found(phrase: str) -> bool:
        return any(_hit_has(hit, phrase) for hit in hits)

    gold_hits = [phrase for phrase in gold if found(phrase)]
    banned_hits = [phrase for phrase in banned if found(phrase)]
    recall = (len(gold_hits) / len(gold)) if gold else None
    relevant = 0
    for hit in hits:
        has_gold = any(_hit_has(hit, phrase) for phrase in gold) if gold else False
        has_bad = any(_hit_has(hit, phrase) for phrase in banned) if banned else False
        if has_gold and not has_bad:
            relevant += 1
    if gold:
        precision = (relevant / len(hits)) if hits else 0.0
    else:
        precision = 1.0 if not hits else 0.0
    contaminated = bool(banned_hits)
    texts = [hit.get("text") or "" for hit in hits]
    agents = [hit.get("agent") for hit in hits]

    if gold and recall != 1.0:
        failures.append(
            {
                "kind": "miss",
                "expected": gold,
                "actual": texts,
                "detail": f"missing {[p for p in gold if p not in gold_hits]}",
            }
        )
    if contaminated:
        failures.append(
            {
                "kind": "contamination",
                "expected": f"top-{K} must not contain {banned}",
                "actual": texts,
                "detail": f"forbidden phrases present: {banned_hits}",
            }
        )
    abstention_ok = None
    if query.get("abstention"):
        abstention_ok = len(hits) == 0
        if not abstention_ok:
            failures.append(
                {
                    "kind": "abstention",
                    "expected": "no memories",
                    "actual": texts,
                    "detail": "the corpus does not contain this answer",
                }
            )
    leakage = False
    if query.get("leakage"):
        # A labeled foreign phrase is a leak. When nothing in this scope is
        # allowed (no gold and no banned phrase), any hit is a leak.
        leakage = bool(banned_hits) if banned else (not gold and len(hits) > 0)
        if leakage:
            failures.append(
                {
                    "kind": "leakage",
                    "expected": "no memory from another scope",
                    "actual": texts,
                    "agents": agents,
                    "detail": "a hit crossed the scope this query is allowed to read",
                }
            )
    attribution_ok = None
    if query.get("gold_agent"):
        top_agent = agents[0] if agents else None
        top_ok = bool(hits) and any(_hit_has(hits[0], phrase) for phrase in gold)
        attribution_ok = top_ok and top_agent == query["gold_agent"]
        if not attribution_ok:
            failures.append(
                {
                    "kind": "attribution",
                    "expected": query["gold_agent"],
                    "actual": top_agent,
                    "detail": f"top hit agent={top_agent!r} text={texts[:1]}",
                }
            )
    if query.get("access_denied") and hits:
        leakage = True
        failures.append(
            {
                "kind": "leakage",
                "expected": "access denied, empty result",
                "actual": texts,
                "detail": "the grant check failed but hits were still returned",
            }
        )
    return {
        "id": query["id"],
        "recall": recall,
        "precision": precision,
        "contaminated": contaminated,
        "hit_at_1": bool(hits) and any(_hit_has(hits[0], phrase) for phrase in gold)
        if gold
        else None,
        "abstention_ok": abstention_ok,
        "attribution_ok": attribution_ok,
        "leakage": leakage,
        "latency_s": query.get("_latency_s"),
        "failures": failures,
        "hits": [
            {
                "text": (hit.get("text") or "")[:500],
                "agent": hit.get("agent"),
                "native_id": hit.get("native_id"),
            }
            for hit in hits
        ],
        "trace": query.get("_trace"),
        "access_denied": query.get("access_denied"),
        "unguarded_hit_count": query.get("_unguarded_hit_count"),
    }


def _edge_set(pairs: list[tuple[str, str]]) -> set[tuple[str, str]]:
    return {tuple(sorted(pair)) for pair in pairs}


def score_links(case: dict, predicted: list[tuple[str, str]]) -> dict | None:
    if "links" not in case:
        return None
    must = _edge_set([(e["a"], e["b"]) for e in case["links"]["must"]])
    banned = _edge_set([(e["a"], e["b"]) for e in case["links"]["must_not"]])
    pred = _edge_set(predicted)
    write_ids = _write_ids(case)
    # Drop gist endpoints that are not writes in this case.
    pred = {edge for edge in pred if edge[0] in write_ids and edge[1] in write_ids}
    tp = pred & must
    fp = pred & banned
    fn = must - pred
    precision = (len(tp) / (len(tp) + len(fp))) if (tp or fp) else 1.0
    recall = (len(tp) / len(must)) if must else 1.0
    why = {}
    for edge in case["links"]["must"] + case["links"]["must_not"]:
        why[tuple(sorted((edge["a"], edge["b"])))] = edge["why"]
    failures = []
    for edge in sorted(fp):
        failures.append(
            {
                "kind": "link_fp",
                "expected": "no link",
                "actual": list(edge),
                "detail": why.get(edge, ""),
            }
        )
    for edge in sorted(fn):
        failures.append(
            {
                "kind": "link_fn",
                "expected": "link",
                "actual": "missing",
                "detail": why.get(edge, ""),
            }
        )
    return {
        "precision": precision,
        "recall": recall,
        "tp": sorted(tp),
        "fp": sorted(fp),
        "fn": sorted(fn),
        "predicted": sorted(pred),
        "failures": failures,
    }


def _write_ids(case: dict) -> set[str]:
    return {w["local_id"] for w in case["writes"]}


def score_supersession(case: dict, query_scores: dict[str, dict]) -> list[dict]:
    rows = []
    for pair in case.get("supersession") or []:
        scored = query_scores[pair["query"]]
        texts = "\n".join(hit["text"] for hit in scored["hits"])
        by_id = {w["local_id"]: w for w in case["writes"]}
        newer = by_id[pair["newer"]]["match"]
        older = by_id[pair["older"]]["match"]
        ok = contains(texts, newer) and not contains(texts, older)
        failure = None
        if not ok:
            failure = {
                "kind": "supersession",
                "expected": f"top-{K} contains {newer!r} and not {older!r}",
                "actual": [hit["text"] for hit in scored["hits"]],
                "detail": pair["why"],
            }
        rows.append(
            {
                "newer": pair["newer"],
                "older": pair["older"],
                "query": pair["query"],
                "ok": ok,
                "failure": failure,
            }
        )
    return rows


def score_archive(
    case: dict, archived: list[str] | None, *, supports_archive: bool
) -> dict | None:
    if not supports_archive:
        return None
    if not case.get("expect_archived") and not case.get("expect_live"):
        return None
    archived_set = set(archived or [])
    failures = []
    archived_ok = []
    for wid in case.get("expect_archived") or []:
        ok = wid in archived_set
        archived_ok.append(ok)
        if not ok:
            failures.append(
                {
                    "kind": "archive",
                    "expected": f"{wid} soft-archived",
                    "actual": sorted(archived_set),
                    "detail": "the older row is still live after dream",
                }
            )
    live_ok = []
    for wid in case.get("expect_live") or []:
        ok = wid not in archived_set
        live_ok.append(ok)
        if not ok:
            failures.append(
                {
                    "kind": "pin",
                    "expected": f"{wid} still live",
                    "actual": sorted(archived_set),
                    "detail": "dream archived a row the case requires to stay",
                }
            )
    return {"archived_ok": archived_ok, "live_ok": live_ok, "failures": failures}


def score_case(
    case: dict,
    queries: list[dict],
    *,
    links: list[tuple[str, str]] | None,
    archived: list[str] | None,
    supports_archive: bool,
    supports_links: bool,
    write_error: str | None = None,
) -> dict:
    by_q = {q["id"]: q for q in queries}
    qscores = []
    failures = []
    if write_error:
        failures.append(
            {
                "kind": "race" if case.get("race") else "error",
                "expected": "writes succeed",
                "actual": write_error,
                "detail": write_error,
            }
        )
    for query in case["queries"]:
        payload = dict(query)
        got = by_q.get(query["id"]) or {
            "hits": [],
            "_latency_s": None,
            "access_denied": None,
        }
        payload["_latency_s"] = got.get("latency_s")
        payload["_trace"] = got.get("trace")
        payload["access_denied"] = got.get("access_denied")
        payload["_unguarded_hit_count"] = got.get("unguarded_hit_count")
        scored = score_query(case, payload, got.get("hits") or [])
        scored["contam_trial"] = bool(query["must_not"])
        scored["leak_trial"] = bool(query.get("leakage"))
        qscores.append(scored)
        for failure in scored["failures"]:
            failure["query"] = query["id"]
            failures.append(failure)
    qindex = {row["id"]: row for row in qscores}
    supers = score_supersession(case, qindex)
    for row in supers:
        if row["failure"]:
            row["failure"]["query"] = row["query"]
            failures.append(row["failure"])
    link_score = score_links(case, links or []) if supports_links else None
    if link_score:
        failures.extend(link_score["failures"])
    archive_score = score_archive(case, archived, supports_archive=supports_archive)
    if archive_score:
        failures.extend(archive_score["failures"])
    passed = not failures
    return {
        "id": case["id"],
        "passed": passed,
        "race_trial": bool(case.get("race")),
        "queries": qscores,
        "supersession": supers,
        "links": link_score,
        "archive": archive_score,
        "failures": failures,
        "concern": case["concern"],
        "source": case["source"],
    }


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * pct
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def aggregate(
    case_scores: list[dict], *, supports_links: bool, supports_archive: bool
) -> dict:
    recalls = []
    precisions = []
    hits = []
    leaks = 0
    attr = []
    abstain = []
    latencies = []
    link_tp = link_fp = link_fn = 0
    super_ok = []
    archive_ok = []
    live_ok = []
    race_flags = []
    for case in case_scores:
        for query in case["queries"]:
            if query["recall"] is not None:
                recalls.append(query["recall"])
                precisions.append(query["precision"])
                if query["hit_at_1"] is not None:
                    hits.append(1.0 if query["hit_at_1"] else 0.0)
            if query["attribution_ok"] is not None:
                attr.append(1.0 if query["attribution_ok"] else 0.0)
            if query["abstention_ok"] is not None:
                abstain.append(1.0 if query["abstention_ok"] else 0.0)
            if query["latency_s"] is not None:
                latencies.append(float(query["latency_s"]))
        if case["links"]:
            link_tp += len(case["links"]["tp"])
            link_fp += len(case["links"]["fp"])
            link_fn += len(case["links"]["fn"])
        for row in case["supersession"]:
            super_ok.append(1.0 if row["ok"] else 0.0)
        if case["archive"]:
            archive_ok.extend(
                1.0 if ok else 0.0 for ok in case["archive"]["archived_ok"]
            )
            live_ok.extend(1.0 if ok else 0.0 for ok in case["archive"]["live_ok"])
        if case.get("race_trial"):
            race_flags.append(1.0 if case["passed"] else 0.0)
    # Contamination and leakage trials are stamped by the runner so a query
    # with no must_not list does not dilute the rate. Recompute from failures
    # when the stamp is absent: any query that recorded contaminated was a trial
    # only if the case file said so. The runner always stamps.
    contam_trials = [
        q for c in case_scores for q in c["queries"] if q.get("contam_trial")
    ]
    leak_trials = [q for c in case_scores for q in c["queries"] if q.get("leak_trial")]
    if contam_trials:
        contam = sum(1.0 if q["contaminated"] else 0.0 for q in contam_trials) / len(
            contam_trials
        )
    else:
        contam = None
    if leak_trials:
        leaks = sum(1 for q in leak_trials if q["leakage"])
    link_precision = None
    link_recall = None
    if supports_links and (link_tp or link_fp or link_fn):
        link_precision = link_tp / (link_tp + link_fp) if (link_tp or link_fp) else 1.0
        link_recall = link_tp / (link_tp + link_fn) if (link_tp or link_fn) else 1.0
    metrics = {
        "recall_at_5": _mean(recalls),
        "precision_at_5": _mean(precisions),
        "hit_at_1": _mean(hits),
        "contamination_at_5": contam,
        "link_precision": link_precision,
        "link_recall": link_recall,
        "link_tp": link_tp if supports_links else None,
        "link_fp": link_fp if supports_links else None,
        "link_fn": link_fn if supports_links else None,
        "supersession": _mean(super_ok),
        "archive": _mean(archive_ok) if supports_archive else None,
        "live_retention": _mean(live_ok) if supports_archive else None,
        "leakage_events": leaks,
        "attribution": _mean(attr),
        "abstention": _mean(abstain),
        "race": _mean(race_flags),
        "search_p50_s": _percentile(latencies, 0.50),
        "search_p95_s": _percentile(latencies, 0.95),
        "cases": len(case_scores),
        "cases_passed": sum(1 for c in case_scores if c["passed"]),
        "queries": sum(len(c["queries"]) for c in case_scores),
    }
    metrics["meets_standard"] = meets_standard(metrics)
    return metrics


def meets_standard(metrics: dict) -> bool:
    for name, (op, bound) in GATES.items():
        value = metrics.get(name)
        if value is None:
            continue
        if op == ">=" and not value >= bound:
            return False
        if op == "<=" and not value <= bound:
            return False
        if op == "==" and value != bound:
            return False
    return True


def regressions(current: dict, baseline: dict, *, system: str) -> list[str]:
    """Return human-readable regressions of current against the committed baseline."""
    previous = (baseline.get("systems") or {}).get(system)
    if previous is None:
        return [f"{system}: no baseline entry"]
    found = []
    for name, (op, _bound) in GATES.items():
        if name == "search_p95_s":
            continue
        old = previous.get(name)
        new = current.get(name)
        if old is None or new is None:
            continue
        if name in ZERO_SLACK:
            if op == "==" and new != old and new > old:
                found.append(f"{system} {name} {old} -> {new}")
            elif op == ">=" and new < old:
                found.append(f"{system} {name} {old} -> {new}")
            continue
        if op == ">=" and new < old - REGRESSION_DROP:
            found.append(
                f"{system} {name} dropped {old:.3f} -> {new:.3f} "
                f"(tolerance {REGRESSION_DROP})"
            )
        if op == "<=" and new > old + REGRESSION_DROP:
            found.append(
                f"{system} {name} rose {old:.3f} -> {new:.3f} "
                f"(tolerance {REGRESSION_DROP})"
            )
    return found
