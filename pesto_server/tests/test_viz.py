"""/viz endpoints: graph export shape, add-events cursor, pending, gating."""

import datetime
import uuid
from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app

_NS_ID = str(uuid.uuid4())
_HEADERS = {"X-API-Key": "lk_test"}
_T0 = datetime.datetime(2026, 7, 1, 12, 0, tzinfo=datetime.timezone.utc)


def _make_store(access: dict | None = None) -> AsyncMock:
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    store.get_namespace_access = AsyncMock(return_value=access)
    return store


async def _get(store, path, params=None):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            return await client.get(path, headers=_HEADERS, params=params or {})


def _graph_store():
    store = _make_store()
    store.list_recent_actions = AsyncMock(
        return_value=[(2, "gist text", _T0), (1, "memory text", _T0)]
    )
    store.get_action_subgraphs = AsyncMock(
        return_value=[
            {
                "id": 1,
                "action_text": "memory text",
                "field": "work",
                "agent_id": "default",
                "namespace_id": None,
                "goals": ["ship safely"],
                "entities": ["deploy"],
                "emotional_valence": [],
                "temporal_scope": [],
                "constraints": [],
            },
            {
                "id": 2,
                "action_text": "gist text",
                "field": "work",
                "agent_id": "__dream__",
                "namespace_id": None,
                "goals": [],
                "entities": ["deploy"],
                "emotional_valence": [],
                "temporal_scope": [],
                "constraints": [],
            },
        ]
    )
    store.get_action_metadata = AsyncMock(
        return_value={
            1: (0.7, 3, _T0, None, None, None),
            2: (0.5, 0, _T0, _T0, None, 0.9),
        }
    )
    store.get_linked_action_ids = AsyncMock(return_value={1: [2], 2: [1]})
    return store


async def test_graph_shape_and_gist_flag():
    store = _graph_store()
    resp = await _get(store, "/viz/graph", {"agent_id": "default"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["scope"] == {"agent_id": "default", "namespace_id": None}
    assert body["truncated"] is False
    nodes = {n["id"]: n for n in body["nodes"]}
    assert set(nodes) == {1, 2}
    n1 = nodes[1]
    assert n1["text"] == "memory text"
    assert n1["field"] == "work"
    assert n1["salience"] == 0.7
    assert n1["retrieval_count"] == 3
    assert n1["created_at"] == _T0.isoformat()
    assert n1["last_retrieved_at"] is None
    assert n1["is_gist"] is False
    assert n1["rf"] == {
        "goals": ["ship safely"],
        "entities": ["deploy"],
        "emotional_valence": [],
        "temporal_scope": [],
        "constraints": [],
    }
    assert nodes[2]["is_gist"] is True
    assert body["links"] == [{"source": 1, "target": 2}]


async def test_graph_scope_flows_to_store_and_acl_enforced():
    # namespace scope: ACL checked, store called with namespace_id
    store = _graph_store()
    store.get_namespace_access = AsyncMock(return_value=None)  # not found
    resp = await _get(store, "/viz/graph", {"namespace_id": _NS_ID, "agent_id": "a1"})
    assert resp.status_code == 404

    store = _graph_store()
    store.get_namespace_access = AsyncMock(
        return_value={
            "read_policy": "grant",
            "write_policy": "grant",
            "is_member": True,
            "can_read": False,
            "can_write": False,
        }
    )
    resp = await _get(store, "/viz/graph", {"namespace_id": _NS_ID})
    assert resp.status_code == 403


async def test_graph_truncation_flag():
    store = _graph_store()
    resp = await _get(store, "/viz/graph", {"agent_id": "default", "limit": 1})
    assert resp.status_code == 200
    body = resp.json()
    # store returned 2 rows for limit+1=2 fetch -> truncated, only 1 node kept
    assert body["truncated"] is True
    assert len(body["nodes"]) == 1
    store.list_recent_actions.assert_awaited_once()
    assert store.list_recent_actions.await_args.kwargs["top_k"] == 2


async def test_add_events_cursor_semantics():
    store = _make_store()
    store.list_add_events = AsyncMock(
        return_value=[
            {"id": 11, "action_id": 5, "created_at": _T0.isoformat()},
            {"id": 12, "action_id": 6, "created_at": _T0.isoformat()},
        ]
    )
    resp = await _get(store, "/viz/add-events", {"since_id": 10})
    assert resp.status_code == 200
    body = resp.json()
    assert [e["id"] for e in body["events"]] == [11, 12]
    assert body["cursor"] == 12
    kwargs = store.list_add_events.await_args.kwargs
    assert kwargs["since_id"] == 10
    assert kwargs["descending"] is False


async def test_add_events_desc_bootstrap_and_empty_cursor():
    store = _make_store()
    store.list_add_events = AsyncMock(return_value=[])
    resp = await _get(store, "/viz/add-events", {"limit": 1, "order": "desc"})
    body = resp.json()
    assert body == {"events": [], "cursor": 0}
    assert store.list_add_events.await_args.kwargs["descending"] is True


async def test_pending_reports_inflight_inbox_count():
    # LIT-076: the endpoint reports queued + mid-write rows, not just
    # 'pending' — otherwise it says "all done" the moment a worker claims.
    store = _make_store()
    store.count_inflight_inbox = AsyncMock(return_value=4)
    resp = await _get(store, "/viz/pending", {"agent_id": "worker"})
    assert resp.status_code == 200
    assert resp.json() == {"pending": 4}
    store.count_inflight_inbox.assert_awaited_once_with("test-tenant", "worker")


async def test_viz_requires_auth():
    store = _make_store()
    store.lookup_api_key = AsyncMock(return_value=None)
    resp = await _get(store, "/viz/graph")
    assert resp.status_code == 401


async def test_playground_mount_gated_by_env(monkeypatch):
    store = _make_store()

    monkeypatch.delenv("PESTO_PLAYGROUND", raising=False)
    resp = await _get(store, "/playground/")
    assert resp.status_code == 404

    monkeypatch.setenv("PESTO_PLAYGROUND", "1")
    resp = await _get(store, "/playground/")
    assert resp.status_code == 200
    assert "Pesto" in resp.text
