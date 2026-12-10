"""Receipt and undo permission checks.

A reader of a Space can see the receipt. An agent without write access
cannot restore, undelete, reverse a supersede, or purge there.
"""

from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app

_NS = "11111111-1111-4111-8111-111111111111"
_HEADERS = {"X-API-Key": "lk_test"}


def _store():
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None, "reader"))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    store.describe_actions = AsyncMock(
        return_value=[
            {"id": 7, "agent_id": "writer", "namespace_id": _NS},
            {"id": 8, "agent_id": "writer", "namespace_id": _NS},
        ]
    )
    store.get_namespace_access = AsyncMock(
        return_value={
            "read_policy": "open",
            "write_policy": "grant",
            "can_read": True,
            "can_write": False,
        }
    )
    store.get_memory_receipt = AsyncMock(
        return_value={
            "id": 7,
            "text": "The cedar note stays on the desk.",
            "agent_id": "writer",
            "api_key_id": 4,
            "api_key_label": "desk",
            "namespace_id": _NS,
            "session_id": "chat-cedar",
            "source": "rest",
            "created_at": "2026-05-02T15:00:00+00:00",
            "archived_at": "2026-05-03T15:00:00+00:00",
            "deleted_at": None,
            "purged": False,
            "replaces": [],
            "replaced_by": [],
            "events": [
                {
                    "type": "archive",
                    "actor_agent": "dream",
                    "reason": "Dream pass: folded into a shorter note.",
                }
            ],
        }
    )
    store.restore_memory = AsyncMock(return_value=True)
    store.undelete_memory = AsyncMock(return_value=True)
    store.undo_supersede = AsyncMock(return_value={"older_restored": True})
    store.purge_memory = AsyncMock(return_value=True)
    return store


async def _client(store):
    app = create_app(store=store)
    manager = LifespanManager(app)
    await manager.__aenter__()
    client = AsyncClient(
        transport=ASGITransport(app=manager.app), base_url="http://test"
    )
    return manager, client


async def test_reader_sees_the_receipt_and_cannot_undo():
    store = _store()
    manager, client = await _client(store)
    try:
        receipt = await client.get("/memories/7/receipt", headers=_HEADERS)
        assert receipt.status_code == 200
        body = receipt.json()
        assert body["text"] == "The cedar note stays on the desk."
        assert body["agent_id"] == "writer"
        assert body["api_key_label"] == "desk"
        assert body["session_id"] == "chat-cedar"
        assert body["source"] == "rest"
        assert "folded into a shorter note" in body["events"][0]["reason"]

        denied = await client.post(
            "/memories/7/restore",
            headers=_HEADERS,
            json={"reason": "Put the cedar note back."},
        )
        assert denied.status_code == 403
        assert "write access" in denied.json()["detail"]
        store.restore_memory.assert_not_awaited()

        undone = await client.post(
            "/memories/7/undelete",
            headers=_HEADERS,
            json={"reason": "Undo the delete."},
        )
        assert undone.status_code == 403
        store.undelete_memory.assert_not_awaited()

        supersede = await client.post(
            "/memories/supersede/undo",
            headers=_HEADERS,
            json={
                "newer_id": 8,
                "older_id": 7,
                "reason": "The older cedar note was right.",
            },
        )
        assert supersede.status_code == 403
        store.undo_supersede.assert_not_awaited()

        purge = await client.post(
            "/memories/7/purge",
            headers=_HEADERS,
            json={"reason": "Erase it."},
        )
        assert purge.status_code == 403
        store.purge_memory.assert_not_awaited()
    finally:
        await client.aclose()
        await manager.__aexit__(None, None, None)


async def _purge(store, key_result):
    store.lookup_api_key = AsyncMock(return_value=key_result)
    manager, client = await _client(store)
    try:
        return await client.post(
            "/memories/7/purge",
            headers=_HEADERS,
            json={"reason": "Erase the cedar note."},
        )
    finally:
        await client.aclose()
        await manager.__aexit__(None, None, None)


async def test_writer_cannot_purge_and_admin_can():
    """Write access is not enough. Only a tenant-admin key may purge."""
    writer = _store()
    writer.get_namespace_access = AsyncMock(
        return_value={
            "read_policy": "open",
            "write_policy": "open",
            "can_read": True,
            "can_write": True,
        }
    )
    writer.describe_actions = AsyncMock(
        return_value=[{"id": 7, "agent_id": "writer", "namespace_id": _NS}]
    )
    denied = await _purge(writer, ("test-tenant", 1, None, "writer"))
    assert denied.status_code == 403
    assert denied.json()["detail"] == "Tenant-admin key required"
    writer.purge_memory.assert_not_awaited()

    owner = _store()
    owner.describe_actions = AsyncMock(
        return_value=[{"id": 7, "agent_id": "writer", "namespace_id": None}]
    )
    own = await _purge(owner, ("test-tenant", 1, None, "writer"))
    assert own.status_code == 403
    assert own.json()["detail"] == "Tenant-admin key required"
    owner.purge_memory.assert_not_awaited()

    admin = _store()
    admin.describe_actions = AsyncMock(
        return_value=[{"id": 7, "agent_id": "writer", "namespace_id": _NS}]
    )
    allowed = await _purge(admin, ("test-tenant", 2, None, None))
    assert allowed.status_code == 200
    assert allowed.json() == {"purged": 7}
    admin.purge_memory.assert_awaited()
