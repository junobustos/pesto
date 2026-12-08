"""/keys against real Postgres (LIT-074): the full self-service lifecycle —
mint, authenticate with the minted key, list, tenant-scoped revoke, cap."""

import hashlib
import os
import secrets
import uuid

import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert, text

from pesto_core.long_term.schema import api_keys
from pesto_server.app import create_app
from pesto_server.limits import max_active_keys_per_tenant

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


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
    return f"test_keys_{uuid.uuid4().hex[:8]}"


@pytest.fixture
async def api_key(store, tenant):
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
                key_hash=key_hash, tenant_id=tenant, label="fixture"
            )
        )
    return raw_key


@pytest_asyncio.fixture
async def http_client(store):
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app),
            base_url="http://test",
        ) as client:
            yield client


async def test_key_lifecycle(store, tenant, api_key, http_client):
    # mint
    resp = await http_client.post(
        "/keys", headers={"X-API-Key": api_key}, json={"label": "second-device"}
    )
    assert resp.status_code == 201, resp.text
    minted = resp.json()
    assert minted["api_key"].startswith("lk_")
    assert minted["key"]["label"] == "second-device"
    key_id = minted["key"]["id"]

    # the minted key authenticates as the SAME tenant
    resp = await http_client.get("/tenant", headers={"X-API-Key": minted["api_key"]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["tenant_id"] == tenant
    assert body["agent_id"] is None
    assert body["key_scope"] == "tenant"

    # listing shows both, newest first, no hashes anywhere
    resp = await http_client.get("/keys", headers={"X-API-Key": api_key})
    keys = resp.json()["keys"]
    assert [k["label"] for k in keys] == ["second-device", "fixture"]
    assert all("hash" not in k and "key_hash" not in k for k in keys)

    # revoke the minted key: it stops authenticating, the fixture key lives on
    resp = await http_client.delete(f"/keys/{key_id}", headers={"X-API-Key": api_key})
    assert resp.status_code == 200
    resp = await http_client.get("/tenant", headers={"X-API-Key": minted["api_key"]})
    assert resp.status_code == 401
    resp = await http_client.get("/tenant", headers={"X-API-Key": api_key})
    assert resp.status_code == 200

    # double-revoke is a 404, not a crash
    resp = await http_client.delete(f"/keys/{key_id}", headers={"X-API-Key": api_key})
    assert resp.status_code == 404


async def test_revoke_is_tenant_scoped_cross_tenant(
    store, tenant, api_key, http_client
):
    # a second tenant with its own key
    other_tenant = f"test_keys_{uuid.uuid4().hex[:8]}"
    other_raw = "lk_" + secrets.token_urlsafe(32)
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenants (tenant_id) VALUES (:tid) ON CONFLICT DO NOTHING"
            ),
            {"tid": other_tenant},
        )
        result = await conn.execute(
            insert(api_keys)
            .values(
                key_hash=hashlib.sha256(other_raw.encode()).hexdigest(),
                tenant_id=other_tenant,
                label="other",
            )
            .returning(api_keys.c.id)
        )
        other_key_id = result.scalar_one()

    # tenant A cannot revoke tenant B's key — and B keeps working
    resp = await http_client.delete(
        f"/keys/{other_key_id}", headers={"X-API-Key": api_key}
    )
    assert resp.status_code == 404
    resp = await http_client.get("/tenant", headers={"X-API-Key": other_raw})
    assert resp.status_code == 200


async def test_mint_cap(store, tenant, api_key, http_client, monkeypatch):
    # fixture key counts as 1 active; fill to the cap, then expect 409
    monkeypatch.setattr(
        "pesto_server.routes.keys.max_active_keys_per_tenant", lambda: 5
    )
    for _ in range(4):
        resp = await http_client.post("/keys", headers={"X-API-Key": api_key}, json={})
        assert resp.status_code == 201
    resp = await http_client.post("/keys", headers={"X-API-Key": api_key}, json={})
    assert resp.status_code == 409


async def test_mint_more_than_legacy_cap_of_five(store, tenant, api_key, http_client):
    """The default key cap is above the old limit of 5."""
    assert max_active_keys_per_tenant() > 5
    for i in range(6):
        resp = await http_client.post(
            "/keys",
            headers={"X-API-Key": api_key},
            json={"label": f"agent-{i}", "agent_id": f"agent-{i}"},
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["key"]["agent_id"] == f"agent-{i}"


async def test_bound_key_management_is_scoped(store, tenant, api_key, http_client):
    headers = {"X-API-Key": api_key}

    async def mint(agent):
        response = await http_client.post(
            "/keys", headers=headers, json={"agent_id": agent}
        )
        assert response.status_code == 201
        return response.json()

    own = await mint("alice")
    second = await mint("alice")
    other = await mint("bob")
    other_tenant = f"test_keys_{uuid.uuid4().hex[:8]}"
    outsider_key = "lk_" + secrets.token_urlsafe(32)
    outsider_id = await store.create_api_key(
        other_tenant,
        hashlib.sha256(outsider_key.encode()).hexdigest(),
        "outsider",
        agent_id="alice",
    )
    bound = {"X-API-Key": own["api_key"]}
    listing = await http_client.get("/keys", headers=bound)
    assert {k["id"] for k in listing.json()["keys"]} == {
        own["key"]["id"],
        second["key"]["id"],
    }
    admin_keys = (await http_client.get("/keys", headers=headers)).json()["keys"]
    admin_id = next(k["id"] for k in admin_keys if k["agent_id"] is None)
    for key_id in (other["key"]["id"], admin_id, outsider_id, 999999999):
        assert (
            await http_client.delete(f"/keys/{key_id}", headers=bound)
        ).status_code == 404
    assert (
        await http_client.delete(f"/keys/{second['key']['id']}", headers=bound)
    ).status_code == 200
    assert (await http_client.get("/keys")).status_code == 401
    assert (
        await http_client.get("/tenant", headers={"X-API-Key": other["api_key"]})
    ).status_code == 200


async def test_namespace_mutations_require_tenant_admin(
    store, tenant, api_key, http_client
):
    headers = {"X-API-Key": api_key}
    minted = await http_client.post(
        "/keys", headers=headers, json={"agent_id": "alice"}
    )
    bound = {"X-API-Key": minted.json()["api_key"]}
    minted_other = await http_client.post(
        "/keys", headers=headers, json={"agent_id": "bob"}
    )
    other_bound = {"X-API-Key": minted_other.json()["api_key"]}
    created = await http_client.post(
        "/namespaces", headers=headers, json={"name": "shared"}
    )
    assert created.status_code == 201
    namespace = created.json()["namespace_id"]
    operations = [
        ("POST", "/namespaces", {"name": "blocked"}),
        ("POST", f"/namespaces/{namespace}/agents", {"agent_id": "alice"}),
        ("DELETE", f"/namespaces/{namespace}/agents/alice", None),
        ("DELETE", f"/namespaces/{namespace}", None),
    ]
    for method, path, body in operations:
        assert (
            await http_client.request(method, path, headers=bound, json=body)
        ).status_code == 403
        assert (
            await http_client.request(method, path, headers=other_bound, json=body)
        ).status_code == 403
        assert (await http_client.request(method, path, json=body)).status_code == 401
    assert (
        await http_client.post(
            f"/namespaces/{namespace}/agents",
            headers=headers,
            json={"agent_id": "alice"},
        )
    ).status_code == 200
    assert (
        await http_client.delete(
            f"/namespaces/{namespace}/agents/alice", headers=headers
        )
    ).status_code == 200
    assert (
        await http_client.delete(f"/namespaces/{namespace}", headers=headers)
    ).status_code == 200


async def test_wiki_http_import_dry_run_and_reimport(
    store, tenant, api_key, http_client
):
    import io
    import zipfile
    from pathlib import Path

    ns = await store.create_namespace(tenant, "wiki", "open", "open")
    namespace_id = ns["namespace_id"]
    fixture = Path(__file__).resolve().parents[2] / "tests/fixtures/okf/finance"
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        for file in fixture.rglob("*"):
            if file.is_file():
                archive.write(file, file.relative_to(fixture).as_posix())
    headers = {"X-API-Key": api_key}

    async def do_import(dry_run=False):
        return await http_client.post(
            "/wiki/import",
            headers=headers,
            data={"namespace_id": namespace_id, "dry_run": str(dry_run).lower()},
            files={"archive": ("synthetic.zip", content.getvalue(), "application/zip")},
        )

    dry = await do_import(True)
    assert dry.status_code == 200, dry.text
    assert await store.list_action_ids(tenant, namespace_id=namespace_id) == []
    first = await do_import()
    assert first.status_code == 200, first.text
    before = await store.list_action_ids(tenant, namespace_id=namespace_id)
    assert before
    second = await do_import()
    assert second.status_code == 200, second.text
    assert await store.list_action_ids(tenant, namespace_id=namespace_id) == before


async def test_admin_status_uses_tenant_database(store, tenant, api_key, http_client):
    resp = await http_client.get("/status", headers={"X-API-Key": api_key})
    assert resp.status_code == 200
    assert resp.json()["db"] is True
    assert isinstance(resp.json()["inbox_pending"], int)


async def test_namespace_management_other_tenant_is_not_found(
    store, tenant, api_key, http_client
):
    owner = {"X-API-Key": api_key}
    ns = await store.create_namespace(tenant, "guarded", "grant", "grant")
    namespace = ns["namespace_id"]
    outsider_key = "lk_" + secrets.token_urlsafe(32)
    other_tenant = f"test_keys_{uuid.uuid4().hex[:8]}"
    await store.create_api_key(
        other_tenant, hashlib.sha256(outsider_key.encode()).hexdigest(), "admin"
    )
    outsider = {"X-API-Key": outsider_key}
    assert (
        await http_client.post(
            f"/namespaces/{namespace}/agents", headers=outsider, json={"agent_id": "x"}
        )
    ).status_code == 404
    assert (
        await http_client.delete(f"/namespaces/{namespace}/agents/x", headers=outsider)
    ).status_code == 404
    assert (
        await http_client.delete(f"/namespaces/{namespace}", headers=outsider)
    ).status_code == 404
    assert (
        await http_client.delete(f"/namespaces/{namespace}", headers=owner)
    ).status_code == 200


async def test_wiki_import_auth_and_lenient_matrix(store, tenant, api_key, http_client):
    import io
    import zipfile

    owner = {"X-API-Key": api_key}
    alice = await http_client.post("/keys", headers=owner, json={"agent_id": "alice"})
    bob = await http_client.post("/keys", headers=owner, json={"agent_id": "bob"})
    alice_headers = {"X-API-Key": alice.json()["api_key"]}
    bob_headers = {"X-API-Key": bob.json()["api_key"]}
    ns = await store.create_namespace(tenant, "wiki-acl", "grant", "grant")
    namespace_id = ns["namespace_id"]
    await store.grant_agent(namespace_id, "alice", True, True)
    outside = "lk_" + secrets.token_urlsafe(32)
    outside_tenant = f"other_{uuid.uuid4().hex[:8]}"
    await store.create_api_key(
        outside_tenant, hashlib.sha256(outside.encode()).hexdigest(), "outside"
    )
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr(
            "note.md", "---\ntype: Note\ntitle: Note\n---\n\nSynthetic note.\n"
        )
        archive.writestr(
            "log.md", "# Wiki Log\n\n## [2026-01-06] note | Note\n- Synthetic entry.\n"
        )

    async def run(headers, **form):
        return await http_client.post(
            "/wiki/import",
            headers=headers,
            data={"namespace_id": namespace_id, **form},
            files={"archive": ("test.zip", payload.getvalue(), "application/zip")},
        )

    assert (await run(None)).status_code == 401
    assert (await run({"X-API-Key": outside})).status_code == 404
    assert (await run(bob_headers)).status_code == 403
    assert (await run(alice_headers, agent_id="bob")).status_code == 403
    strict = await run(alice_headers)
    assert strict.status_code == 422
    assert any(
        v["rule"] == "log-date-heading" for v in strict.json()["detail"]["violations"]
    )
    assert await store.list_action_ids(tenant, namespace_id=namespace_id) == []
    result = await run(alice_headers, lenient="true", dry_run="true")
    assert result.status_code == 200, result.text
    admin_result = await run(owner, agent_id="alice", lenient="true", dry_run="true")
    assert admin_result.status_code == 200, admin_result.text
    assert await store.list_action_ids(tenant, namespace_id=namespace_id) == []


async def test_key_endpoint_authentication_and_bound_creation_matrix(
    store, tenant, api_key, http_client
):
    admin = {"X-API-Key": api_key}
    for method, path, body in (
        ("GET", "/keys", None),
        ("POST", "/keys", {}),
        ("DELETE", "/keys/1", None),
    ):
        response = await http_client.request(method, path, json=body)
        assert response.status_code == 401

    alice = await http_client.post(
        "/keys", headers=admin, json={"agent_id": "alice", "label": "alice"}
    )
    bob = await http_client.post(
        "/keys", headers=admin, json={"agent_id": "bob", "label": "bob"}
    )
    assert alice.status_code == bob.status_code == 201
    alice_headers = {"X-API-Key": alice.json()["api_key"]}
    bob_headers = {"X-API-Key": bob.json()["api_key"]}
    for caller, owner, other in (
        (alice_headers, "alice", "bob"),
        (bob_headers, "bob", "alice"),
    ):
        created = await http_client.post(
            "/keys", headers=caller, json={"label": "rotation"}
        )
        assert created.status_code == 201
        assert created.json()["key"]["agent_id"] == owner
        assert (
            await http_client.post("/keys", headers=caller, json={"agent_id": other})
        ).status_code == 403
        assert (
            await http_client.post("/keys", headers=caller, json={"tenant_admin": True})
        ).status_code == 403
        listed = await http_client.get("/keys", headers=caller)
        assert listed.status_code == 200
        assert all(key["agent_id"] == owner for key in listed.json()["keys"])


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


async def test_replace_label_revokes_only_matching_keys(store, tenant, http_client):
    other_tenant = f"{tenant}_other"
    old_host = "lk_" + secrets.token_urlsafe(32)
    kept = "lk_" + secrets.token_urlsafe(32)
    other = "lk_" + secrets.token_urlsafe(32)
    replacement = "lk_" + secrets.token_urlsafe(32)
    await store.create_api_key(tenant, _hash(old_host), "host")
    await store.create_api_key(tenant, _hash(kept), "playground")
    await store.create_api_key(other_tenant, _hash(other), "host")

    await store.create_api_key_replacing_label(tenant, _hash(replacement), "host")

    assert (
        await http_client.get("/tenant", headers={"X-API-Key": old_host})
    ).status_code == 401
    replaced = await http_client.get("/tenant", headers={"X-API-Key": replacement})
    assert replaced.status_code == 200
    assert replaced.json()["tenant_id"] == tenant
    assert (
        await http_client.get("/tenant", headers={"X-API-Key": kept})
    ).status_code == 200
    other_ok = await http_client.get("/tenant", headers={"X-API-Key": other})
    assert other_ok.status_code == 200
    assert other_ok.json()["tenant_id"] == other_tenant
