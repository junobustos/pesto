"""POST /documents: parse at the edge, 202 enqueue, error mapping (ADR-009)."""

import uuid
from io import BytesIO
from unittest.mock import AsyncMock

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app

_NS_ID = str(uuid.uuid4())
_HEADERS = {"X-API-Key": "lk_test"}


def _make_store(access: dict | None = None) -> AsyncMock:
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("test-tenant", 1, None))
    store.count_recent_requests = AsyncMock(return_value=0)
    store.log_usage = AsyncMock()
    store.get_namespace_access = AsyncMock(return_value=access)
    return store


async def _post_document(store, *, filename, content, data=None, base=None):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        if base is not None:
            from pesto_server.app import get_app_state

            get_app_state().pool.get = lambda tid, aid="default": base
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            files = {"file": (filename, BytesIO(data if data is not None else b""))}
            return await client.post(
                "/documents", headers=_HEADERS, files=files, data=content
            )


async def test_text_document_returns_202_and_enqueues():
    store = _make_store()
    base = AsyncMock()
    base.add_document = AsyncMock()

    resp = await _post_document(
        store,
        filename="notes.txt",
        content={},
        data=b"the cat sat on the mat",
        base=base,
    )

    assert resp.status_code == 202
    body = resp.json()
    assert body["queued"] is True
    assert body["filename"] == "notes.txt"
    base.add_document.assert_awaited_once_with(
        "the cat sat on the mat",
        namespace_id=None,
        session_id=None,
        source="rest",
        api_key_id=1,
    )


async def test_unsupported_extension_returns_415():
    store = _make_store()
    base = AsyncMock()
    resp = await _post_document(
        store, filename="data.xyz", content={}, data=b"junk", base=base
    )
    assert resp.status_code == 415
    base.add_document.assert_not_awaited()


async def test_empty_text_returns_422():
    store = _make_store()
    base = AsyncMock()
    resp = await _post_document(
        store, filename="empty.txt", content={}, data=b"   ", base=base
    )
    assert resp.status_code == 422
    base.add_document.assert_not_awaited()


async def test_namespace_write_acl_enforced():
    store = _make_store(
        access={
            "read_policy": "grant",
            "write_policy": "grant",
            "is_member": True,
            "can_read": True,
            "can_write": False,
        }
    )
    base = AsyncMock()
    resp = await _post_document(
        store,
        filename="notes.txt",
        content={"agent_id": "reader", "namespace_id": _NS_ID},
        data=b"some text",
        base=base,
    )
    assert resp.status_code == 403
    base.add_document.assert_not_awaited()
