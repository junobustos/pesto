"""Receipts and undo against Postgres.

Covers an add, a dream supersede, an archive, a soft delete, and each undo.
Skipped when no database URL is configured.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import uuid

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert, text

from pesto_core.long_term.consolidation import DreamConfig, Dreamer
from pesto_core.long_term.consolidation.report import DreamReport
from pesto_core.long_term.receipts import DREAM_MERGE_REASON, DREAM_SUPERSEDE_REASON
from pesto_core.long_term.schema import api_keys
from pesto_core.memory_base.schemas import Memory
from pesto_core.reference_frame.schemas import ReferenceFrame

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")
VEC = [0.2] * 384


@pytest.fixture(scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    opened = PostgresMemoryStore(connection_string=DATABASE_URL)
    await opened.setup()
    yield opened
    await opened.close()


@pytest.fixture
def tenant():
    return f"receipts_{uuid.uuid4().hex[:8]}"


def _memory(action: str) -> Memory:
    return Memory(
        action=action,
        reference_frame=ReferenceFrame(entities=["northwind"]),
    )


def _embeddings():
    return {"entities": [("northwind", VEC)]}


class _Judge:
    async def generate(self, prompt, **kwargs):
        return '{"update": true}'


async def _noop_rf(_text):
    return ReferenceFrame()


async def _noop_persist(*_args, **_kwargs):
    return 0


async def test_add_supersede_archive_delete_and_each_undo(store, tenant):
    older = await store.add_memory(
        tenant,
        "clerk",
        _memory("The hiring freeze at Northwind is still in effect."),
        _embeddings(),
    )
    newer = await store.add_memory(
        tenant,
        "clerk",
        _memory("The hiring freeze at Northwind has been lifted."),
        _embeddings(),
    )
    older_id = older["action_id"]
    newer_id = newer["action_id"]

    key_hash = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenants (tenant_id) VALUES (:tid) ON CONFLICT DO NOTHING"
            ),
            {"tid": tenant},
        )
        key_id = (
            await conn.execute(
                insert(api_keys)
                .values(key_hash=key_hash, tenant_id=tenant, label="desk")
                .returning(api_keys.c.id)
            )
        ).scalar_one()

    await store.log_add_event(
        tenant,
        agent_id="clerk",
        namespace_id=None,
        action_id=newer_id,
        session_id="chat-northwind",
        source="rest",
        rf={"entities": ["northwind"]},
        salience=0.5,
        links_created=1,
        linked_action_ids=[older_id],
        duration_ms=4,
        api_key_id=key_id,
    )
    added = await store.get_memory_receipt(tenant, newer_id)
    assert added["text"].startswith("The hiring freeze at Northwind has been lifted")
    assert added["agent_id"] == "clerk"
    assert added["api_key_id"] == key_id
    assert added["api_key_label"] == "desk"
    assert added["session_id"] == "chat-northwind"
    assert added["source"] == "rest"
    assert added["created_at"]
    assert any(event["type"] == "add" for event in added["events"])

    dreamer = Dreamer(
        store,
        None,
        _Judge(),
        tenant,
        agent_id="clerk",
        rf_generator=_noop_rf,
        persist_gist=_noop_persist,
        config=DreamConfig(rem_enabled=False, supersession_max_pairs=4),
    )
    report = DreamReport(tenant_id=tenant, scope="agent:clerk")
    await dreamer._run_supersession(report)
    assert report.memories_superseded == 1

    superseded = await store.get_memory_receipt(tenant, older_id)
    assert superseded["archived_at"] is not None
    assert superseded["replaced_by"][0]["id"] == newer_id
    assert DREAM_SUPERSEDE_REASON in superseded["replaced_by"][0]["reason"]
    assert any(
        event["type"] == "archive" and event["reason"] == DREAM_SUPERSEDE_REASON
        for event in superseded["events"]
    )
    assert any(event["actor_agent"] == "clerk" for event in superseded["events"])

    replacing = await store.get_memory_receipt(tenant, newer_id)
    assert replacing["replaces"][0]["id"] == older_id
    assert replacing["replaces"][0]["reason"] == DREAM_SUPERSEDE_REASON

    undone = await store.undo_supersede(
        tenant,
        newer_id,
        older_id,
        reason="The freeze note was still right.",
        actor_agent="clerk",
        actor_key_id=key_id,
    )
    assert undone["older_restored"] is True
    assert undone["newer_kept"] is True
    restored_edge = await store.get_memory_receipt(tenant, older_id)
    assert restored_edge["archived_at"] is None
    assert restored_edge["replaced_by"] == []
    assert restored_edge["events"][-1]["type"] == "undo_supersede"
    assert restored_edge["events"][-1]["actor_agent"] == "clerk"
    assert restored_edge["events"][-1]["reason"] == "The freeze note was still right."
    assert newer_id in await store.list_action_ids(tenant, agent_id="clerk")
    assert older_id in await store.list_action_ids(tenant, agent_id="clerk")

    assert (
        await store.archive_actions(
            tenant,
            [older_id],
            actor="clerk",
            reason="Set aside after review.",
            actor_key_id=key_id,
        )
        == 1
    )
    archived = await store.get_memory_receipt(tenant, older_id)
    assert archived["archived_at"] is not None
    assert archived["events"][-1]["type"] == "archive"
    assert archived["events"][-1]["reason"] == "Set aside after review."
    assert await store.restore_memory(
        tenant,
        older_id,
        reason="Needed in search again.",
        actor_agent="clerk",
        actor_key_id=key_id,
    )
    brought_back = await store.get_memory_receipt(tenant, older_id)
    assert brought_back["archived_at"] is None
    assert brought_back["events"][-1]["type"] == "restore"
    assert brought_back["events"][-1]["reason"] == "Needed in search again."

    assert await store.delete_memory(
        tenant,
        older_id,
        reason="Removed the freeze note.",
        actor_agent="clerk",
        actor_key_id=key_id,
    )
    deleted = await store.get_memory_receipt(tenant, older_id)
    assert deleted["deleted_at"] is not None
    assert deleted["text"].startswith("The hiring freeze at Northwind is still")
    assert deleted["events"][-1]["type"] == "delete"
    assert deleted["events"][-1]["actor_agent"] == "clerk"
    assert deleted["events"][-1]["reason"] == "Removed the freeze note."
    assert older_id not in await store.list_action_ids(tenant, agent_id="clerk")
    assert await store.get_action_subgraphs(tenant, [older_id]) == []

    assert await store.undelete_memory(
        tenant,
        older_id,
        reason="Put the freeze note back.",
        actor_agent="clerk",
        actor_key_id=key_id,
    )
    undeleted = await store.get_memory_receipt(tenant, older_id)
    assert undeleted["deleted_at"] is None
    assert undeleted["events"][-1]["type"] == "undelete"
    assert older_id in await store.list_action_ids(tenant, agent_id="clerk")

    assert await store.purge_memory(
        tenant,
        older_id,
        reason="Purge the freeze note.",
        actor_agent="clerk",
        actor_key_id=key_id,
    )
    purged = await store.get_memory_receipt(tenant, older_id)
    assert purged["purged"] is True
    assert purged["text"].startswith("The hiring freeze at Northwind is still")
    assert purged["events"][-1]["type"] == "purge"
    assert purged["events"][-1]["reason"] == "Purge the freeze note."
    assert await store.get_memory_receipt(f"{tenant}_other", older_id) is None


async def test_dream_merge_records_why(store, tenant):
    first = await store.add_memory(
        tenant, "clerk", _memory("Northwind keeps a cedar desk."), _embeddings()
    )
    second = await store.add_memory(
        tenant, "clerk", _memory("Northwind moved the cedar desk."), _embeddings()
    )
    gist = await store.add_memory(
        tenant,
        "clerk",
        _memory("Northwind has a cedar desk that was moved."),
        _embeddings(),
    )
    archived, _links = await store.demote_cluster(
        tenant,
        gist["action_id"],
        [first["action_id"], second["action_id"]],
        run_id=str(uuid.uuid4()),
        actor="dream",
    )
    assert archived == 2
    receipt = await store.get_memory_receipt(tenant, first["action_id"])
    assert receipt["archived_at"] is not None
    merge = receipt["events"][-1]
    assert merge["type"] == "merge"
    assert merge["actor_agent"] == "dream"
    assert merge["reason"] == DREAM_MERGE_REASON
    assert merge["related_memory_id"] == gist["action_id"]


async def test_reader_cannot_undo_in_a_space(store, tenant):
    created = await store.create_namespace(tenant, "Research", "open", "grant")
    namespace_id = created["namespace_id"]
    await store.grant_agent(namespace_id, "reader", True, False)
    saved = await store.add_memory(
        tenant,
        "writer",
        _memory("The cedar note stays on the desk."),
        _embeddings(),
        namespace_id=namespace_id,
    )
    memory_id = saved["action_id"]
    await store.archive_actions(
        tenant,
        [memory_id],
        actor="writer",
        reason="Set aside the cedar note.",
    )
    raw_key = "lk_" + secrets.token_urlsafe(32)
    async with store._engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tenants (tenant_id) VALUES (:tid) ON CONFLICT DO NOTHING"
            ),
            {"tid": tenant},
        )
        await conn.execute(
            insert(api_keys).values(
                key_hash=hashlib.sha256(raw_key.encode()).hexdigest(),
                tenant_id=tenant,
                label="reader",
                agent_id="reader",
            )
        )
    from pesto_server.app import create_app

    app = create_app(store=store)
    headers = {"X-API-Key": raw_key}
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            receipt = await client.get(
                f"/memories/{memory_id}/receipt", headers=headers
            )
            assert receipt.status_code == 200, receipt.text
            body = receipt.json()
            assert "cedar note" in body["text"]
            assert body["events"][-1]["reason"] == "Set aside the cedar note."
            denied = await client.post(
                f"/memories/{memory_id}/restore",
                headers=headers,
                json={"reason": "Put the cedar note back."},
            )
            assert denied.status_code == 403
            assert "write access" in denied.json()["detail"]
    still = await store.get_memory_receipt(tenant, memory_id)
    assert still["archived_at"] is not None
