"""Agent list includes key and grant holders. Removal keeps shared memory."""

import hashlib
import json
import os
import secrets
import uuid

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame.schemas import ReferenceFrame

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


def _frame():
    return Memory(action="note", reference_frame=ReferenceFrame())


async def test_agent_access_lifecycle_keeps_shared_memories():
    if not DATABASE_URL:
        pytest.skip("Disposable DATABASE_URL not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore
    from pesto_server.app import create_app

    store = PostgresMemoryStore(connection_string=DATABASE_URL)
    await store.setup()
    tenant = "test_agents_" + uuid.uuid4().hex[:8]
    try:
        app = create_app(store=store)
        async with LifespanManager(app) as manager:
            async with AsyncClient(
                transport=ASGITransport(app=manager.app), base_url="http://test"
            ) as client:

                async def mint(headers, body):
                    response = await client.post("/keys", headers=headers, json=body)
                    assert response.status_code == 201, response.text
                    return response.json()

                admin_raw = "lk_" + secrets.token_urlsafe(18)
                await store.create_api_key(
                    tenant, hashlib.sha256(admin_raw.encode()).hexdigest(), "admin"
                )
                admin = {"X-API-Key": admin_raw}
                helper = await mint(admin, {"label": "Helper", "agent_id": "helper"})
                shown_once = helper["api_key"]
                listed = await client.get("/keys", headers=admin)
                assert listed.status_code == 200
                assert shown_once not in json.dumps(listed.json())
                assert all("key_hash" not in key for key in listed.json()["keys"])
                revoked = await client.delete(
                    f"/keys/{helper['key']['id']}", headers=admin
                )
                assert revoked.status_code == 200, revoked.text
                assert (
                    await client.get("/tenant", headers={"X-API-Key": shown_once})
                ).status_code == 401
                live = await mint(
                    admin, {"label": "Helper again", "agent_id": "helper"}
                )
                live_key = live["api_key"]

                solo = await mint(admin, {"label": "Solo", "agent_id": "solo"})
                assert solo["api_key"] not in json.dumps(
                    (await client.get("/keys", headers=admin)).json()
                )
                ns = await store.create_namespace(tenant, "Shared", "grant", "grant")
                namespace_id = ns["namespace_id"]
                granted = await client.post(
                    f"/namespaces/{namespace_id}/agents",
                    headers=admin,
                    json={"agent_id": "guest", "can_read": True, "can_write": False},
                )
                assert granted.status_code == 200, granted.text
                removed = await client.delete(
                    f"/namespaces/{namespace_id}/agents/guest", headers=admin
                )
                assert removed.status_code == 200, removed.text
                granted = await client.post(
                    f"/namespaces/{namespace_id}/agents",
                    headers=admin,
                    json={"agent_id": "helper", "can_read": True, "can_write": True},
                )
                assert granted.status_code == 200, granted.text
                guest_grant = await client.post(
                    f"/namespaces/{namespace_id}/agents",
                    headers=admin,
                    json={"agent_id": "guest", "can_read": True, "can_write": False},
                )
                assert guest_grant.status_code == 200, guest_grant.text

                agents = (await client.get("/agents", headers=admin)).json()
                names = set(agents["agents"])
                assert {"solo", "helper", "guest"} <= names

                await store.add_memory(
                    tenant,
                    "helper",
                    Memory(action="private note", reference_frame=ReferenceFrame()),
                    {},
                )
                await store.add_memory(
                    tenant,
                    "helper",
                    Memory(action="shared note", reference_frame=ReferenceFrame()),
                    {},
                    namespace_id=namespace_id,
                )
                await store.add_memory(
                    tenant,
                    "other",
                    Memory(action="other private", reference_frame=ReferenceFrame()),
                    {},
                )
                bound = {"X-API-Key": solo["api_key"]}
                assert (
                    await client.delete("/agents/helper", headers=bound)
                ).status_code == 403
                assert (
                    await client.delete(
                        "/agents/helper", headers=bound, params={"memories": "delete"}
                    )
                ).status_code == 403
                assert (
                    await client.delete(
                        "/agents/helper", headers=admin, params={"memories": "nope"}
                    )
                ).status_code == 422
                assert (
                    await client.delete("/agents/__dream__", headers=admin)
                ).status_code == 422
                assert (
                    await client.delete("/agents/%20", headers=admin)
                ).status_code == 422
                still = [
                    row[1] for row in await store.list_recent_actions(tenant, top_k=20)
                ]
                assert {"private note", "shared note", "other private"} <= set(still)

                private_only = await client.delete(
                    "/agents/helper", headers=admin, params={"memories": "delete"}
                )
                assert private_only.status_code == 200, private_only.text
                assert private_only.json()["private_memories_deleted"] == 1
                assert private_only.json()["keys_revoked"] == 0
                assert private_only.json()["grants_removed"] == 0
                assert (
                    await client.get("/tenant", headers={"X-API-Key": live_key})
                ).status_code == 200
                grants_now = await store.list_namespace_agents(tenant, namespace_id)
                assert any(grant["agent_id"] == "helper" for grant in grants_now)
                after_private = [
                    row[1] for row in await store.list_recent_actions(tenant, top_k=20)
                ]
                assert "private note" not in after_private
                assert "shared note" in after_private
                assert "other private" in after_private
                await store.add_memory(
                    tenant,
                    "helper",
                    Memory(action="private note", reference_frame=ReferenceFrame()),
                    {},
                )

                kept = await client.delete("/agents/helper", headers=admin)
                assert kept.status_code == 200, kept.text
                assert kept.json()["private_memories_deleted"] == 0
                assert kept.json()["keys_revoked"] == 1
                assert kept.json()["grants_removed"] == 1
                after_keep = [
                    row[1] for row in await store.list_recent_actions(tenant, top_k=20)
                ]
                assert {"private note", "shared note", "other private"} <= set(
                    after_keep
                )
                assert (
                    await client.get("/tenant", headers={"X-API-Key": live_key})
                ).status_code == 401

                wiped = await client.delete(
                    "/agents/helper", headers=admin, params={"memories": "delete"}
                )
                assert wiped.status_code == 200, wiped.text
                assert wiped.json()["private_memories_deleted"] == 1
                assert wiped.json()["keys_revoked"] == 0
                assert wiped.json()["grants_removed"] == 0
                remaining = [
                    row[1] for row in await store.list_recent_actions(tenant, top_k=20)
                ]
                assert "private note" not in remaining
                assert "shared note" in remaining
                assert "other private" in remaining
                grants = await store.list_namespace_agents(tenant, namespace_id)
                assert all(grant["agent_id"] != "helper" for grant in grants)
    finally:
        await store.close()
