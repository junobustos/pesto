"""/viz endpoints against real Postgres (LIT-068/069).

- Graph export vs store ground truth: nodes/links/archived/tenant isolation,
  namespace scoping.
- Add-events feed: event appears after flush, cursor advances, action_id
  joins the graph.
- The explain parity gate (ADR-019): rehearse=true trace scores must equal
  the retrieval_results rows logged by that same pass, and rehearse=false
  must equal a direct rank_candidates call while leaving no rehearsal marks.

Deterministic FakeLLM (canned RF) + real LocalEmbedder/worker/store, same as
test_audit_integration.py. Skipped if DATABASE_URL unset.
"""

import hashlib
import json
import os
import secrets
import uuid

import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert, select, text

from pesto_core.long_term.activation_retrieval import rank_candidates
from pesto_core.long_term.schema import api_keys, query_logs, retrieval_results
from pesto_server.app import create_app

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


class FakeLLM:
    """Canned RF per topic word: adds and queries decompose identically, so
    activation is exact without a real model."""

    async def generate(
        self,
        prompt: str,
        *,
        model: str | None = None,
        temperature: float | None = None,
        response_schema: dict | None = None,
    ) -> str:
        topic = "deploys" if "deploy" in prompt.lower() else "reviews"
        return json.dumps(
            {
                "goals": [f"ship {topic}"],
                "entities": [topic, "pipeline"],
                "emotional_valence": [],
                "temporal_scope": ["present"],
                "field": "work",
            }
        )


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    store = PostgresMemoryStore(connection_string=DATABASE_URL)
    await store.setup()
    yield store
    await store.close()


@pytest.fixture
def tenant():
    return f"test_viz_{uuid.uuid4().hex[:8]}"


async def _mint_key(store, tenant: str) -> str:
    raw_key = "lk_" + secrets.token_urlsafe(32)
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenants (tenant_id) VALUES (:tid) ON CONFLICT DO NOTHING"
            ),
            {"tid": tenant},
        )
        await conn.execute(
            insert(api_keys).values(
                key_hash=key_hash, tenant_id=tenant, label="viz_test"
            )
        )
    return raw_key


@pytest.fixture
async def api_key(store, tenant):
    return await _mint_key(store, tenant)


@pytest_asyncio.fixture
async def http_client(store):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            yield client


def _fake_llm(tenant: str, agent_id: str = "default"):
    from pesto_server.app import get_app_state

    base = get_app_state().pool.get(tenant, agent_id)
    fake = FakeLLM()
    base._llm_client = fake
    base.long_term_memory._llm_client = fake
    return base


async def _seed(http_client, api_key, texts, *, agent_id="default", ns=None):
    for content in texts:
        resp = await http_client.post(
            "/memories",
            headers={"X-API-Key": api_key},
            json={
                "content": content,
                "agent_id": agent_id,
                "namespace_id": ns,
                "session_id": "viz-int",
            },
        )
        assert resp.status_code == 202, resp.text


async def test_graph_matches_ground_truth_and_isolates(
    store, tenant, api_key, http_client
):
    base = _fake_llm(tenant)
    texts = ["We deploy on Fridays.", "Deploy needs a canary.", "Reviews are strict."]
    await _seed(http_client, api_key, texts)
    await base.flush()

    resp = await http_client.get(
        "/viz/graph", headers={"X-API-Key": api_key}, params={"agent_id": "default"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    got_texts = {n["text"] for n in body["nodes"]}
    assert got_texts == set(texts)
    ids = {n["id"] for n in body["nodes"]}
    assert body["truncated"] is False
    for n in body["nodes"]:
        assert 0.0 <= n["salience"] <= 1.0
        assert n["created_at"] is not None
        assert n["is_gist"] is False
        assert n["rf"]["entities"], "RF values must ride on graph nodes"

    # FakeLLM gives the two deploy memories identical values -> linked; the
    # reviews memory shares 'pipeline' with both. Ground-truth the edge set
    # straight from the store call the endpoint composes.
    linked = await store.get_linked_action_ids(
        tenant, sorted(ids), agent_id="default", namespace_id=None
    )
    expected = set()
    for aid, neighbors in linked.items():
        for nid in neighbors:
            expected.add((min(aid, nid), max(aid, nid)))
    got = {(link["source"], link["target"]) for link in body["links"]}
    assert got == expected and got, "endpoint links must equal store links"

    # tenant isolation: a fresh tenant's key sees nothing
    other_tenant = f"test_viz_{uuid.uuid4().hex[:8]}"
    other_key = await _mint_key(store, other_tenant)
    resp = await http_client.get(
        "/viz/graph", headers={"X-API-Key": other_key}, params={"agent_id": "default"}
    )
    assert resp.json()["nodes"] == []

    # archived rows leave the graph
    victim = sorted(ids)[0]
    archived = await store.archive_actions(tenant, [victim])
    assert archived == 1
    resp = await http_client.get(
        "/viz/graph", headers={"X-API-Key": api_key}, params={"agent_id": "default"}
    )
    left = {n["id"] for n in resp.json()["nodes"]}
    assert victim not in left and len(left) == 2


async def test_add_events_feed_joins_graph(store, tenant, api_key, http_client):
    base = _fake_llm(tenant)

    boot = await http_client.get(
        "/viz/add-events",
        headers={"X-API-Key": api_key},
        params={"limit": 1, "order": "desc"},
    )
    cursor = boot.json()["cursor"]

    await _seed(http_client, api_key, ["Deploy events are audited."])
    await base.flush()

    resp = await http_client.get(
        "/viz/add-events",
        headers={"X-API-Key": api_key},
        params={"since_id": cursor},
    )
    body = resp.json()
    assert len(body["events"]) == 1
    ev = body["events"][0]
    assert body["cursor"] == ev["id"] > cursor
    assert ev["source"] == "rest"
    assert ev["session_id"] == "viz-int"
    assert ev["rf"]["entities"] == ["deploys", "pipeline"]
    assert "job" not in ev["rf"]["entities"]
    assert ev["salience"] is not None
    assert isinstance(ev["links_created"], int)

    graph = await http_client.get(
        "/viz/graph", headers={"X-API-Key": api_key}, params={"agent_id": "default"}
    )
    assert ev["action_id"] in {n["id"] for n in graph.json()["nodes"]}


async def test_explain_parity_gate(store, tenant, api_key, http_client):
    """The executable form of 'validators run production code' (ADR-019)."""
    base = _fake_llm(tenant)
    await _seed(
        http_client,
        api_key,
        ["We deploy on Fridays.", "Deploy needs a canary.", "Reviews are strict."],
    )
    await base.flush()

    # --- rehearse=true: trace rides the SAME pass the query log records
    resp = await http_client.post(
        "/viz/search-explain",
        headers={"X-API-Key": api_key},
        json={"query": "how do we deploy", "top_k": 2, "session_id": "parity"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["trace"]["rehearsed"] is True
    assert body["results"], "seeded corpus must produce results"

    async with store._engine.connect() as conn:
        rows = (
            await conn.execute(
                select(
                    retrieval_results.c.action_id,
                    retrieval_results.c.rank,
                    retrieval_results.c.final_score,
                )
                .select_from(
                    retrieval_results.join(
                        query_logs,
                        query_logs.c.id == retrieval_results.c.query_log_id,
                    )
                )
                .where(
                    query_logs.c.tenant_id == tenant,
                    query_logs.c.session_id == "parity",
                )
            )
        ).fetchall()
    logged = {r[0]: (r[1], r[2]) for r in rows}
    assert logged, "the rehearse=true pass must have logged retrieval_results"
    for r in body["results"]:
        rank, final_score = logged[r["id"]]
        # retrieval_results.rank is 0-based (production log convention);
        # the API response presents 1-based ranks.
        assert r["rank"] == rank + 1
        assert r["final_score"] == final_score, "trace vs logged score must be exact"

    # trace arithmetic reconstructs every serialized candidate
    tr = body["trace"]
    for cand in tr["candidates"]:
        w_sum = (
            sum(
                tr["domain_weights"].get(d, 0.0) * sim
                for d, sim in cand["domain_scores"].items()
            )
            + tr["constants"]["gist_vote_weight"] * cand["gist_score"]
        )
        assert cand["w_sum"] == pytest.approx(w_sum)
        assert cand["voted_score"] == pytest.approx(
            cand["w_sum"] * cand["breadth_bonus"]
        )
        assert cand["pre_link_score"] == pytest.approx(
            cand["voted_score"] * cand["strength"] * cand["confidence_multiplier"]
        )
        assert cand["final_score"] == pytest.approx(
            cand["pre_link_score"]
            + cand["link_bonus"]
            + cand.get("topic_gist_bonus", 0.0)
        )

    # --- rehearse=false: equals a direct rank_candidates call, no side effects
    q_rf = tr["query_rf"]
    graph = await http_client.get(
        "/viz/graph", headers={"X-API-Key": api_key}, params={"agent_id": "default"}
    )
    counts_before = {n["id"]: n["retrieval_count"] for n in graph.json()["nodes"]}

    resp = await http_client.post(
        "/viz/search-explain",
        headers={"X-API-Key": api_key},
        json={
            "query": "how do we deploy",
            "top_k": 2,
            "rehearse": False,
            "query_rf": q_rf,
        },
    )
    body_whatif = resp.json()
    assert body_whatif["trace"]["rehearsed"] is False

    from pesto_server.app import get_app_state

    direct = await rank_candidates(
        store,
        tenant,
        q_rf,
        get_app_state().pool.get(tenant, "default").embedder,
        top_k=2,
        agent_id="default",
        query_text="how do we deploy",
    )
    # Two separate invocations seconds apart: temporal decay reads the wall
    # clock, so scores drift ~1e-6 relative. Identical ranking + near-equal
    # scores is the cross-call guarantee (bit-exactness is asserted above,
    # within the single rehearse=true pass).
    assert [r["id"] for r in body_whatif["results"]] == [aid for aid, _ in direct]
    for r, (_, score) in zip(body_whatif["results"], direct):
        assert r["final_score"] == pytest.approx(score, rel=1e-4)

    graph = await http_client.get(
        "/viz/graph", headers={"X-API-Key": api_key}, params={"agent_id": "default"}
    )
    counts_after = {n["id"]: n["retrieval_count"] for n in graph.json()["nodes"]}
    assert counts_after == counts_before, "what-if mode must not rehearse"


async def test_graph_namespace_scope(store, tenant, api_key, http_client):
    base = _fake_llm(tenant, "agent-a")
    ns = await store.create_namespace(tenant, "viz-shared", "open", "open")
    ns_id = str(ns["namespace_id"])

    await _seed(
        http_client,
        api_key,
        ["Shared deploy knowledge."],
        agent_id="agent-a",
        ns=ns_id,
    )
    await base.flush()

    shared = await http_client.get(
        "/viz/graph",
        headers={"X-API-Key": api_key},
        params={"namespace_id": ns_id, "agent_id": "agent-a"},
    )
    assert {n["text"] for n in shared.json()["nodes"]} == {"Shared deploy knowledge."}
    assert shared.json()["nodes"][0]["namespace_id"] == ns_id

    private = await http_client.get(
        "/viz/graph",
        headers={"X-API-Key": api_key},
        params={"agent_id": "agent-a"},
    )
    assert private.json()["nodes"] == []
