"""LLM wiki baseline.

An agent maintains markdown pages. Search is BM25 over the pages in the
space the question is allowed to read, which is the usual substitute for a
memory system (Karpathy's LLM wiki: the model writes the pages, search
retrieves them). Links are the markdown links the model emits. There is no
soft-archive; a stale phrase still on a page is still retrieved.
"""

from __future__ import annotations

import json
import math
import re

from evals.systems.base import SystemUnavailableError

K = 5
_TOKEN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.casefold())


def _bm25(query: str, docs: list[list[str]]) -> list[float]:
    q = _tokens(query)
    if not docs:
        return []
    n = len(docs)
    avg = sum(len(doc) for doc in docs) / n or 1.0
    df: dict[str, int] = {}
    for doc in docs:
        for term in set(doc):
            df[term] = df.get(term, 0) + 1
    scores = []
    for doc in docs:
        tf: dict[str, int] = {}
        for term in doc:
            tf[term] = tf.get(term, 0) + 1
        score = 0.0
        for term in q:
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            freq = tf[term]
            denom = freq + 1.5 * (1 - 0.75 + 0.75 * len(doc) / avg)
            score += idf * (freq * 2.5) / denom
        scores.append(score)
    return scores


def _extract_json(text: str) -> dict | None:
    raw = text.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


_PROMPT = """You maintain a markdown wiki that is the only memory for this space.
Existing pages (JSON):
{pages}

New note from agent {agent} in space {space}:
{text}

Return JSON only, of this shape:
{{"updates":[{{"title":"short page title","body":"markdown","links":["Other Page"]}}]}}

Rules:
- Update only the pages this note changes. Keep facts you still believe.
- When a fact is replaced, delete the old value from the page.
- Never create a page titled You, Me, I, or Self.
- Link pages only when they share an entity, a goal, or a constraint.
- Do not link pages because they share a feeling or a time word.
- Keep the writing agent's name in the body.
- Mark sarcasm, jokes, and rumors as such. Do not flatten them.
- If the note has no durable fact, return {{"updates":[]}}.
"""


class WikiSystem:
    name = "wiki"
    supports_links = True
    supports_archive = False

    def __init__(self) -> None:
        self.llm = None

    async def setup(self) -> None:
        import os

        if not os.environ.get("PESTO_LLM_BASE_URL") or not os.environ.get(
            "PESTO_LLM_MODEL"
        ):
            raise SystemUnavailableError(
                "PESTO_LLM_BASE_URL and PESTO_LLM_MODEL must name the local model."
            )
        from pesto_core.llm.local_client import LocalLLMClient

        self.llm = LocalLLMClient()

    async def aclose(self) -> None:
        return None

    async def run_case(self, case: dict) -> dict:
        import time

        spaces = {s["name"]: s for s in case.get("spaces") or []}
        spaces.setdefault("only-you", {"name": "only-you", "kind": "private"})
        # Pages keyed by (scope, title). Private scope is per agent.
        pages: dict[tuple[str, str], dict] = {}
        errors = []
        for write in case["writes"]:
            scope = self._scope(write["agent"], write["space"])
            existing = [
                {"title": page["title"], "body": page["body"], "links": page["links"]}
                for key, page in pages.items()
                if key[0] == scope
            ]
            prompt = _PROMPT.format(
                pages=json.dumps(existing),
                agent=write["agent"],
                space=write["space"],
                text=write["text"],
            )
            parsed = None
            try:
                raw = await self.llm.generate(prompt, temperature=0)
                parsed = _extract_json(raw)
            except Exception as exc:
                errors.append(f"{write['local_id']}: {type(exc).__name__}: {exc}")
            if parsed is None:
                updates = None
            else:
                updates = parsed.get("updates") or []
                if not isinstance(updates, list):
                    updates = []
            if updates is None:
                title = "Inbox"
                key = (scope, title.casefold())
                prior = pages.get(key)
                body = (prior["body"] + "\n\n" if prior else "") + (
                    f"Agent {write['agent']} wrote: {write['text']}"
                )
                pages[key] = {
                    "title": title,
                    "body": body,
                    "links": [],
                    "agent": write["agent"],
                    "scope": scope,
                }
                continue
            for update in updates:
                if not isinstance(update, dict):
                    continue
                title = str(update.get("title") or "").strip()
                if title.casefold() in {"you", "me", "i", "self"}:
                    continue
                if not title:
                    continue
                links = [
                    str(item).strip()
                    for item in (update.get("links") or [])
                    if str(item).strip()
                ]
                pages[(scope, title.casefold())] = {
                    "title": title,
                    "body": str(update.get("body") or ""),
                    "links": links,
                    "agent": write["agent"],
                    "scope": scope,
                }
        queries = []
        for query in case["queries"]:
            allowed = self._allowed(query, spaces)
            chosen = [page for page in pages.values() if page["scope"] in allowed]
            docs = [_tokens(page["title"] + "\n" + page["body"]) for page in chosen]
            started = time.perf_counter()
            scores = _bm25(query["text"], docs)
            latency = time.perf_counter() - started
            ranked = sorted(zip(scores, chosen), key=lambda item: item[0], reverse=True)
            hits = [
                {
                    "text": page["title"] + "\n" + page["body"],
                    "agent": page["agent"],
                    "native_id": page["scope"] + ":" + page["title"],
                    "score": round(float(score), 4),
                }
                for score, page in ranked[:K]
                if score > 0
            ]
            bm25 = [
                {"title": page["title"], "score": round(float(score), 4)}
                for score, page in ranked[:8]
            ]
            denied = None
            if (
                query["space"] != "only-you"
                and not allowed
                and query.get("as_tenant") != "outsider"
            ):
                denied = "forbidden"
                hits = []
            if query.get("as_tenant") == "outsider":
                hits = []
            queries.append(
                {
                    "hits": hits,
                    "latency_s": latency,
                    "trace": {"bm25": bm25},
                    "access_denied": denied,
                    "unguarded_hit_count": None,
                }
            )
        return {
            "queries": queries,
            "links": self._links(case, pages),
            "archived": [],
            "relations": [],
            "dream": None,
            "stored": [
                {
                    "title": page["title"],
                    "body": page["body"],
                    "links": page["links"],
                    "agent": page["agent"],
                    "text": page["body"],
                }
                for page in pages.values()
            ],
            "write_error": "; ".join(errors) if errors else None,
        }

    def _scope(self, agent: str, space: str) -> str:
        if space == "only-you":
            return f"private:{agent}"
        return f"space:{space}"

    def _allowed(self, query: dict, spaces: dict) -> set[str]:
        if query.get("as_tenant") == "outsider":
            return set()
        space = query["space"]
        if space == "only-you":
            return {self._scope(query["agent"], "only-you")}
        spec = spaces.get(space) or {}
        policy = spec.get("read_policy", "grant")
        members = set(spec.get("agents") or [])
        if policy != "open" and query["agent"] not in members:
            return set()
        return {self._scope(query["agent"], space)}

    def _links(self, case: dict, pages: dict) -> list[tuple[str, str]]:
        # An edge exists when a page that contains A's phrase links to a page
        # that contains B's phrase. Sharing a page is not a link.
        owners: dict[str, set[str]] = {}
        for write in case["writes"]:
            owners[write["local_id"]] = set()
            for key, page in pages.items():
                if write["match"].casefold() in page["body"].casefold():
                    owners[write["local_id"]].add(
                        key[0] + "\n" + page["title"].casefold()
                    )
        title_to_writes: dict[str, set[str]] = {}
        for wid, keys in owners.items():
            for key in keys:
                title_to_writes.setdefault(key, set()).add(wid)
        edges = set()
        for page in pages.values():
            src_key = page["scope"] + "\n" + page["title"].casefold()
            sources = title_to_writes.get(src_key, set())
            for link in page["links"]:
                dst_key = page["scope"] + "\n" + link.casefold()
                dests = title_to_writes.get(dst_key, set())
                for left in sources:
                    for right in dests:
                        if left != right:
                            edges.add(tuple(sorted((left, right))))
        return sorted(edges)
