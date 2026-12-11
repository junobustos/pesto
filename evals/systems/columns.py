"""Plain database columns.

One SQLite table: tenant, agent, space, text, embedding, created_at.
Retrieval is cosine similarity over the embedding column with a WHERE on
tenant, agent, and space. No links, no dream, no salience, no supersession.
The embedding model is the same MiniLM Pesto uses, so the gap is the memory
machinery rather than the vector.
"""

from __future__ import annotations

import sqlite3
import struct

K = 5


def _cosine(left: list[float], right: list[float]) -> float:
    dot = 0.0
    na = 0.0
    nb = 0.0
    for a, b in zip(left, right):
        dot += a * b
        na += a * a
        nb += b * b
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / ((na**0.5) * (nb**0.5))


def _pack(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def _unpack(blob: bytes) -> list[float]:
    count = len(blob) // 4
    return list(struct.unpack(f"{count}f", blob))


class ColumnsSystem:
    name = "columns"
    supports_links = False
    supports_archive = False

    def __init__(self, embedder=None) -> None:
        self.embedder = embedder

    async def setup(self) -> None:
        if self.embedder is None:
            from pesto_core.embed.local_client import LocalEmbedder

            self.embedder = LocalEmbedder()

    async def aclose(self) -> None:
        return None

    async def run_case(self, case: dict) -> dict:
        import time
        import uuid

        spaces = {s["name"]: s for s in case.get("spaces") or []}
        spaces.setdefault("only-you", {"name": "only-you", "kind": "private"})
        tenant = "col_" + uuid.uuid4().hex[:8]
        db = sqlite3.connect(":memory:")
        db.execute(
            """
            CREATE TABLE memories (
                local_id TEXT PRIMARY KEY,
                tenant TEXT NOT NULL,
                agent TEXT NOT NULL,
                space TEXT NOT NULL,
                body TEXT NOT NULL,
                embedding BLOB NOT NULL
            )
            """
        )
        texts = [w["text"] for w in case["writes"]]
        vectors = await self.embedder.embed_batch(texts) if texts else []
        for write, vector in zip(case["writes"], vectors):
            db.execute(
                "INSERT INTO memories VALUES (?, ?, ?, ?, ?, ?)",
                (
                    write["local_id"],
                    tenant,
                    write["agent"],
                    write["space"],
                    write["text"],
                    _pack(vector),
                ),
            )
        db.commit()
        queries = []
        for query in case["queries"]:
            started = time.perf_counter()
            qvec = (await self.embedder.embed_batch([query["text"]]))[0]
            rows = self._rows(db, query, spaces, tenant)
            ranked = sorted(
                ((_cosine(qvec, _unpack(row[4])), row) for row in rows),
                key=lambda item: item[0],
                reverse=True,
            )
            latency = time.perf_counter() - started
            denied = self._denied(query, spaces)
            hits = []
            if not denied and query.get("as_tenant") != "outsider":
                hits = [
                    {
                        "text": row[3],
                        "agent": row[1],
                        "native_id": row[0],
                        "score": round(float(score), 4),
                    }
                    for score, row in ranked[:K]
                ]
            queries.append(
                {
                    "hits": hits,
                    "latency_s": latency,
                    "trace": None,
                    "access_denied": denied,
                    "unguarded_hit_count": None,
                }
            )
        stored = [
            {
                "local_id": write["local_id"],
                "agent": write["agent"],
                "text": write["text"],
            }
            for write in case["writes"]
        ]
        db.close()
        return {
            "queries": queries,
            "links": [],
            "archived": [],
            "relations": [],
            "dream": None,
            "stored": stored,
            "write_error": None,
        }

    def _denied(self, query: dict, spaces: dict) -> str | None:
        if query.get("as_tenant") == "outsider" or query["space"] == "only-you":
            return None
        spec = spaces.get(query["space"]) or {}
        if spec.get("read_policy", "grant") == "open":
            return None
        if query["agent"] not in set(spec.get("agents") or []):
            return "forbidden"
        return None

    def _rows(self, db, query, spaces, tenant):
        if query.get("as_tenant") == "outsider":
            return []
        if query["space"] == "only-you":
            return db.execute(
                """
                SELECT local_id, agent, space, body, embedding
                FROM memories
                WHERE tenant = ? AND agent = ? AND space = 'only-you'
                """,
                (tenant, query["agent"]),
            ).fetchall()
        spec = spaces.get(query["space"]) or {}
        if spec.get("read_policy", "grant") != "open" and query["agent"] not in set(
            spec.get("agents") or []
        ):
            return []
        return db.execute(
            """
            SELECT local_id, agent, space, body, embedding
            FROM memories
            WHERE tenant = ? AND space = ?
            """,
            (tenant, query["space"]),
        ).fetchall()
