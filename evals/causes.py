"""Concrete failure causes from what a run stored and what search returned.

The wording cites the rows and scores of this run. It does not tell the
reader to go inspect a trace.
"""

from __future__ import annotations


def _snip(text: str, limit: int = 160) -> str:
    flat = " ".join((text or "").split())
    if len(flat) <= limit:
        return flat
    return flat[: limit - 3] + "..."


def _query(case: dict, failure: dict) -> dict | None:
    qid = failure.get("query")
    for query in case.get("queries") or []:
        if query.get("id") == qid:
            return query
    return None


def _hits(case: dict, failure: dict) -> list[dict]:
    query = _query(case, failure)
    if query is None:
        return []
    return list(query.get("hits") or [])


def _final_rows(case: dict, failure: dict) -> list[dict]:
    query = _query(case, failure) or {}
    final = (query.get("trace") or {}).get("final") or []
    return [row for row in final if isinstance(row, dict)]


def _trace_row(case: dict, failure: dict, hit: dict, index: int) -> dict | None:
    final = _final_rows(case, failure)
    local_id = hit.get("local_id")
    for row in final:
        if local_id is not None and row.get("local_id") == local_id:
            return row
    if 0 <= index < len(final):
        return final[index]
    return None


def _forbidden_phrases(failure: dict) -> list[str]:
    import ast

    detail = str(failure.get("detail") or "")
    if "present:" not in detail:
        return []
    blob = detail.split("present:", 1)[1].strip()
    try:
        value = ast.literal_eval(blob)
    except (SyntaxError, ValueError):
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    return []


def _query_rf(case: dict, failure: dict) -> dict:
    query = _query(case, failure)
    return ((query or {}).get("trace") or {}).get("query_rf") or {}


def _dream_counts(case: dict) -> tuple[int, int]:
    judged = 0
    superseded = 0
    for scope in (case.get("dream") or {}).get("reports") or []:
        report = scope.get("report") or {}
        judged += int(report.get("supersession_pairs_judged") or 0)
        superseded += int(report.get("memories_superseded") or 0)
    return judged, superseded


def _stored_texts(case: dict) -> list[str]:
    texts = []
    for row in case.get("stored") or []:
        if isinstance(row, str):
            texts.append(row)
        elif isinstance(row, dict):
            texts.append(str(row.get("text") or row.get("body") or ""))
    return [text for text in texts if text]


def _contains(text: str, phrase: str) -> bool:
    return phrase.casefold() in (text or "").casefold()


def _phrases(failure: dict) -> list[str]:
    expected = failure.get("expected")
    if isinstance(expected, list):
        return [str(item) for item in expected]
    if isinstance(expected, str) and expected.startswith("top-"):
        return []
    return []


def explain(system: str, failure: dict, case: dict) -> str:
    if system == "pesto":
        return _pesto(failure, case)
    if system == "mem0":
        return _mem0(failure, case)
    if system == "wiki":
        return _wiki(failure, case)
    if system == "columns":
        return _columns(failure, case)
    return (
        f"{system} failed ({failure.get('kind')}) on the stored rows "
        "and the hits below."
    )


def _pesto(failure: dict, case: dict) -> str:
    kind = failure.get("kind")
    hits = _hits(case, failure)
    hit_bits = [
        f"#{index + 1} agent={hit.get('agent')} text={_snip(hit.get('text') or '')!r}"
        for index, hit in enumerate(hits[:5])
    ]
    shown = "; ".join(hit_bits) if hit_bits else "no hits"
    judged, superseded = _dream_counts(case)
    frame = _query_rf(case, failure)
    entities = frame.get("entities") or []
    field = frame.get("field") or ""

    if kind == "abstention":
        top = hits[0] if hits else {}
        row = _trace_row(case, failure, top, 0) if top else None
        score = None if row is None else row.get("score")
        text_score = None if row is None else row.get("text_score")
        return (
            f"Search returned {_snip(top.get('text') or '')!r} "
            f"(final score {score}, text_score {text_score}, "
            f"query entities {entities}). retrieve_by_activation in "
            "activation_retrieval.py has no score floor, so the nearest "
            "neighbor is always eligible."
        )
    if kind == "contamination":
        return _pesto_contamination(failure, case, hits)
    if kind == "miss":
        relations = case.get("relations") or []
        archived = relations and any(
            row.get("type") == "supersedes" for row in relations
        )
        if archived or superseded:
            return (
                f"The gold phrase is absent from search. Dream judged "
                f"{judged} supersession pairs and archived {superseded} "
                "(dreamer._run_supersession). activate_by_domain drops rows "
                f"with archived_at set, so this query only saw: {shown}."
            )
        return (
            "The gold phrase is not in the top 5. "
            f"Returned: {shown}. Query frame field={field!r} entities={entities}. "
            "Ranking is activation_retrieval._rank_candidates; the gold row "
            "did not place in that top 5."
        )
    if kind == "archive":
        live = case.get("archived") or []
        why = (
            "candidate_pairs in consolidation/supersede.py only pairs notes "
            "that share an exact subject tag, and it drops identity and job. "
            "These notes did not share such a tag, so nothing was archived."
            if judged == 0
            else "The model did not mark this older row as the one to replace."
        )
        return (
            f"Dream judged {judged} supersession pairs and archived "
            f"{superseded} (dreamer._run_supersession). Archived local ids "
            f"this run: {live}. {why}"
        )
    if kind == "supersession":
        if judged == 0:
            return (
                f"Dream judged 0 supersession pairs and archived {superseded}. "
                "candidate_pairs in consolidation/supersede.py only pairs notes "
                "that share an exact subject tag, and it drops the generic tags "
                "identity and job. These notes did not share such a tag, so "
                "dreamer._run_supersession left every row live. "
                f"Search returned: {shown}."
            )
        return (
            f"Dream judged {judged} pairs and archived {superseded} "
            "(dreamer._run_supersession), and the older phrase is still in "
            f"the top 5: {shown}. A row that still carries the old wording "
            "was not the one the model marked as replaced."
        )
    if kind == "link_fp":
        pair = failure.get("actual")
        extra = ""
        pair_ids = set(pair) if isinstance(pair, list) else set()
        if pair_ids == {"offer", "role"}:
            extra = (
                " These ids are the occupation and the job offer. "
                "annotate_frame in reference_frame/markers.py adds the exact "
                "entity 'job' to every sentence filed as work, so the offer "
                "joins the occupation cluster and add_memory links them "
                "(_postgres_memory.py)."
            )
        elif field == "work" and "job" in {str(item).casefold() for item in entities}:
            extra = (
                " The query frame filed field=work and entity 'job'. "
                "annotate_frame in reference_frame/markers.py adds that exact "
                "marker to every work-field sentence, and add_memory links on "
                "it (_postgres_memory.py)."
            )
        return (
            f"action_links contains {pair}. Edges are inserted in "
            "_postgres_memory.add_memory when links.shares_any_tag matches, "
            "and dreamer._run_rem can add two-hop edges. The gold forbids "
            f"this pair.{extra}"
        )
    if kind == "link_fn":
        return (
            f"The required edge {failure.get('actual')} is missing. "
            "pairs_from_shared_tags (links.py) only joins a shared goal, "
            "entity, or constraint after reference_frame/logic.py extraction "
            "and the identity/job markers in reference_frame/markers.py. "
            "Those two frames did not share one."
        )
    if kind == "attribution":
        top = hits[0] if hits else {}
        return (
            f"Top hit agent was {failure.get('actual')!r}; the gold author is "
            f"{failure.get('expected')!r}. source_agent_id is actions.agent_id, "
            "copied in retrieve_by_activation_with_ids "
            f"(activation_retrieval.py). Top text: {_snip(top.get('text') or '')!r}."
        )
    if kind == "leakage":
        return (
            f"A hit crossed the scope this query may read. Returned: {shown}. "
            "Private search filters agent_id and namespace_id IS NULL in "
            "activate_by_domain. Namespace grants are checked by "
            "pesto_server/access.py before that call."
        )
    if kind == "pin":
        return (
            "Dream archived a row this case requires to stay live. "
            "set_memory_pinned sets actions.pinned_at, and "
            "dreamer._run_supersession is supposed to leave that older note "
            f"in search. Archived ids in this run: {case.get('archived')}."
        )
    if kind == "race":
        return (
            "The concurrent writes did not leave a retrievable fact. "
            f"Writer error: {failure.get('actual')}. The path is "
            "short_term_memory plus _postgres_memory.add_memory."
        )
    if kind == "error":
        return f"The case raised before scoring: {failure.get('actual')}."
    return f"Pesto {kind} failed. Search returned: {shown}."


def _pesto_contamination(failure: dict, case: dict, hits: list[dict]) -> str:
    phrases = _forbidden_phrases(failure)
    matched = None
    matched_index = 0
    for index, hit in enumerate(hits):
        text = hit.get("text") or ""
        if phrases and any(_contains(text, phrase) for phrase in phrases):
            matched = hit
            matched_index = index
            break
    if matched is None and hits:
        matched = hits[-1]
        matched_index = len(hits) - 1
    row = (
        _trace_row(case, failure, matched, matched_index)
        if matched is not None
        else None
    )
    if row is None:
        return (
            "A forbidden phrase is in the returned texts "
            f"{[_snip(hit.get('text') or '') for hit in hits]}. "
            "retrieve_by_activation has no cutoff, so a short corpus fills "
            "the top 5 with every remaining neighbor (activation_retrieval.py)."
        )
    bonus = row.get("link_bonus") or 0
    neighbors = row.get("link_neighbors") or []
    if bonus and neighbors:
        return (
            f"Forbidden memory {_snip(matched.get('text') or '')!r} stayed in "
            f"the top 5 with final score {row.get('score')}, text_score "
            f"{row.get('text_score')}, and link_bonus {bonus} from neighbors "
            f"{neighbors}. add_memory writes that edge when shares_any_tag "
            "matches (_postgres_memory.py, links.py), and "
            "activation_retrieval.py adds LINK_BONUS_ALPHA on top of the "
            "text vote."
        )
    return (
        f"Forbidden memory {_snip((matched or {}).get('text') or '')!r} "
        f"ranked in the top 5 with final score {row.get('score')}, "
        f"text_score {row.get('text_score')}, and link_bonus {bonus}. "
        "No link pulled it in. retrieve_by_activation has no score floor, "
        "so with fewer live rows than k=5 every neighbor is returned "
        "(activation_retrieval.py)."
    )


def _mem0(failure: dict, case: dict) -> str:
    kind = failure.get("kind")
    hits = _hits(case, failure)
    stored = case.get("stored") or []
    stored_texts = []
    empty_writes = []
    for row in stored:
        if not isinstance(row, dict):
            stored_texts.append(str(row))
            continue
        text = str(row.get("text") or "")
        if text:
            stored_texts.append(text)
        if row.get("added") == 0:
            empty_writes.append(row.get("local_id"))
    preview = [_snip(text) for text in stored_texts[:6]]
    phrases = _phrases(failure)
    held = [
        text
        for text in stored_texts
        if any(_contains(text, phrase) for phrase in phrases)
    ]
    if kind == "miss" and not hits:
        if not stored_texts:
            ids = [row.get("local_id") for row in stored if isinstance(row, dict)]
            return (
                "Mem0 search returned []. get_all for this case's scopes also "
                f"returned no memories. add(infer=True) results were empty for "
                f"writes {ids or empty_writes}. Extraction stored nothing, so "
                "this is a write miss, not a search miss. The model returned "
                "no fact JSON that Mem0 could insert (mem0 issues 3441 and "
                "2758)."
            )
        if not held and phrases:
            return (
                "Mem0 search returned []. get_all shows extraction stored "
                f"{preview}, and none of those strings contain {phrases}. "
                "infer=True kept a paraphrase or a different fact and dropped "
                "the labeled phrase. The vector and BM25 search had no row "
                "that could match the gold phrase."
            )
        if held:
            return (
                "Mem0 search returned [] even though get_all still holds "
                f"{[_snip(text) for text in held[:3]]}, which contains {phrases}. "
                "Hybrid search (MiniLM dense plus fastembed Qdrant/bm25) did "
                "not return that row for this query and filter. This is a "
                "search miss."
            )
    if kind == "miss" and hits and phrases and not held:
        returned = [_snip(hit.get("text") or "") for hit in hits[:3]]
        return (
            f"Search returned {returned}. get_all stored {preview}. Neither "
            f"contains {phrases}. infer=True rewrote the note and dropped the "
            "labeled phrase before search ran."
        )
    if kind in {"contamination", "supersession"}:
        if not stored_texts:
            ids = [row.get("local_id") for row in stored if isinstance(row, dict)]
            return (
                "Mem0 search returned no row that could be a current fact. "
                "get_all is empty and add(infer=True) stored nothing for "
                f"writes {ids or empty_writes}. Extraction stored nothing, so "
                "there was no newer fact to outrank the old one. This is a "
                "write miss, not a ranking miss."
            )
        if phrases and not held:
            return (
                "Search returned "
                f"{[_snip(hit.get('text') or '') for hit in hits[:3]]}. "
                f"get_all stored {preview}, and none of those strings contain "
                f"{phrases}. infer=True dropped the labeled phrase, so the "
                "old and new values were never both available to rank."
            )
        returned = [_snip(hit.get("text") or "") for hit in hits[:4]]
        return (
            f"Search returned {returned}. get_all currently holds {preview}. "
            "Mem0 2.0.1 keeps extracted facts side by side (no soft-archive). "
            "The older phrase is still in the top 5 because hybrid search "
            "ranked that stored fact next to the newer one."
        )
    if kind == "abstention":
        returned = [_snip(hit.get("text") or "") for hit in hits[:3]]
        return (
            f"Search returned {returned} for a question the writes do not "
            "answer. get_all holds {preview}. Mem0 search has no abstention "
            "cutoff, so the nearest stored fact is returned."
        )
    if kind == "attribution":
        top = hits[0] if hits else {}
        return (
            f"Top hit agent was {failure.get('actual')!r}; gold author is "
            f"{failure.get('expected')!r}. Mem0 returned "
            f"{_snip(top.get('text') or '')!r}. agent_id is whatever infer "
            "stored in metadata for that fact."
        )
    if kind == "race":
        return (
            "The concurrent adds did not leave a retrievable 'dock 4' fact. "
            f"get_all holds {preview}. add(infer=True) results: {stored[:4]}."
        )
    if kind == "leakage":
        return (
            f"Search returned {[_snip(hit.get('text') or '') for hit in hits[:3]]} "
            "under the filter for the scope that must not see those notes. "
            f"get_all for the searched filter holds {preview}."
        )
    returned = [_snip(hit.get("text") or "") for hit in hits[:3]]
    return (
        f"Mem0 {kind} failed. Search returned {returned}. "
        f"get_all / add results: {preview or stored[:4]}."
    )


def _wiki(failure: dict, case: dict) -> str:
    kind = failure.get("kind")
    pages = [row for row in (case.get("stored") or []) if isinstance(row, dict)]
    titles = [
        f"{row.get('title')} links={row.get('links')}: "
        f"{_snip(row.get('body') or row.get('text') or '')}"
        for row in pages[:6]
    ]
    hits = _hits(case, failure)
    phrases = _phrases(failure)
    holding = [
        row
        for row in pages
        if any(_contains(str(row.get("body") or ""), phrase) for phrase in phrases)
    ]
    if kind == "miss" and phrases and not holding:
        return (
            f"No wiki page contains {phrases}. The maintainer rewrote the "
            f"notes and dropped that phrase. Pages now: {titles or ['(none)']}."
        )
    if kind == "miss" and holding:
        query = _query(case, failure) or {}
        scores = (query.get("trace") or {}).get("bm25") or []
        return (
            f"Page {holding[0].get('title')!r} still contains {phrases}, but "
            f"BM25 did not place it in the returned hits. Scores: {scores[:5]}. "
            "Search keeps only pages with score > 0, at most 5."
        )
    if kind in {"contamination", "supersession"}:
        returned = [_snip(hit.get("text") or "") for hit in hits[:3]]
        return (
            f"A retrieved page still contains the forbidden phrase. Hits: "
            f"{returned}. The ingest prompt tells the model to delete a "
            f"replaced value. Pages now: {titles}."
        )
    if kind == "link_fp":
        return (
            f"The model wrote a markdown link for forbidden pair "
            f"{failure.get('actual')}. Pages: {titles}. The prompt allows a "
            "link only for a shared entity, goal, or constraint."
        )
    if kind == "link_fn":
        return (
            f"No page holding one note links to a page holding the other. "
            f"Gold reason: {failure.get('detail')}. Pages: {titles}."
        )
    if kind == "error":
        return (
            f"The wiki ingest raised before a normal result: {failure.get('actual')}. "
            f"Pages captured: {titles or ['(none)']}."
        )
    if kind == "abstention":
        returned = [_snip(hit.get("text") or "") for hit in hits[:2]]
        return (
            f"BM25 returned {returned} for a question no page answers. "
            "There is no score floor above 0, so a weak lexical overlap "
            f"still counts. Pages: {titles}."
        )
    if kind == "attribution":
        top = hits[0] if hits else {}
        return (
            f"Top page agent was {failure.get('actual')!r}; gold author is "
            f"{failure.get('expected')!r}. The page text is "
            f"{_snip(top.get('text') or '')!r}. The agent stamped on a page "
            "is the last writer who updated it."
        )
    returned = [_snip(hit.get("text") or "") for hit in hits[:3]]
    return f"Wiki {kind} failed. Hits: {returned}. Pages: {titles}."


def _columns(failure: dict, case: dict) -> str:
    kind = failure.get("kind")
    hits = _hits(case, failure)
    stored = [
        _snip(str(row.get("text") or ""))
        for row in (case.get("stored") or [])
        if isinstance(row, dict)
    ]
    scored = [
        f"{_snip(hit.get('text') or '')} cosine={hit.get('score')}" for hit in hits[:4]
    ]
    if kind in {"contamination", "supersession", "archive"}:
        return (
            "The table still holds every write "
            f"({stored[:6]}). Ranking is cosine over the embedding column "
            "with a WHERE on tenant, agent, and space. There is no "
            "supersession and no archive, so an older sentence stays in the "
            f"top 5 whenever the filtered corpus is smaller than k=5. "
            f"Returned: {scored}."
        )
    if kind == "abstention":
        return (
            "Cosine search has no score floor. The nearest stored row was "
            f"returned: {scored or stored[:2]}. The question is not in the "
            "table."
        )
    if kind == "miss":
        return (
            f"Cosine top 5 was {scored}. Stored rows: {stored[:6]}. "
            "A stored row that holds the gold phrase ranked below the cutoff "
            "or the phrase is absent from the text column."
        )
    if kind == "attribution":
        top = hits[0] if hits else {}
        return (
            f"Top row agent was {failure.get('actual')!r}; gold author is "
            f"{failure.get('expected')!r}. The agent column on that row is "
            f"the writer. Text: {_snip(top.get('text') or '')!r}."
        )
    return f"Columns {kind} failed. Stored {stored[:6]}. Returned {scored}."
