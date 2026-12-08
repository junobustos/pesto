"""Stdio authentication: explicit local trust, or an API key with binding.

The process refuses to start when neither ``PESTO_API_KEY`` nor
``PESTO_STDIO_AUTH=local`` is set. A key uses the same tenant and agent
binding as HTTP. Tests that talk to Postgres skip without ``DATABASE_URL``.
"""

import os
import secrets
import uuid
from unittest.mock import AsyncMock

import pytest
from fastmcp.exceptions import ToolError

from pesto_server.auth import hash_api_key
from pesto_server.config import ServerConfig
from pesto_server.stdio import (
    STDIO_AUTH_REQUIRED,
    StdioAuthConfig,
    StdioAuthError,
    authenticate_stdio,
    stdio_auth_from_env,
)


def test_stdio_auth_requires_an_explicit_choice(monkeypatch):
    monkeypatch.delenv("PESTO_API_KEY", raising=False)
    monkeypatch.delenv("PESTO_STDIO_AUTH", raising=False)
    with pytest.raises(StdioAuthError) as exc:
        stdio_auth_from_env()
    message = str(exc.value)
    assert message == STDIO_AUTH_REQUIRED
    assert "PESTO_API_KEY" in message
    assert "PESTO_STDIO_AUTH=local" in message


def test_stdio_local_mode_keeps_the_env_tenant(monkeypatch):
    monkeypatch.setenv("PESTO_STDIO_AUTH", "local")
    monkeypatch.setenv("PESTO_TENANT_ID", "desk")
    monkeypatch.delenv("PESTO_API_KEY", raising=False)
    config = stdio_auth_from_env()
    assert config == StdioAuthConfig(mode="local", tenant_id="desk")


def test_stdio_local_mode_defaults_the_tenant_and_rejects_a_key(monkeypatch):
    monkeypatch.setenv("PESTO_STDIO_AUTH", "local")
    monkeypatch.delenv("PESTO_TENANT_ID", raising=False)
    monkeypatch.delenv("PESTO_API_KEY", raising=False)
    assert stdio_auth_from_env().tenant_id == "default"

    monkeypatch.setenv("PESTO_API_KEY", "lk_secret")
    with pytest.raises(StdioAuthError, match="cannot be combined"):
        stdio_auth_from_env()


def test_stdio_key_mode_strips_the_key_and_rejects_unknown_modes(monkeypatch):
    monkeypatch.setenv("PESTO_API_KEY", " lk_secret ")
    monkeypatch.setenv("PESTO_TENANT_ID", "desk")
    monkeypatch.delenv("PESTO_STDIO_AUTH", raising=False)
    config = stdio_auth_from_env()
    assert config.mode == "key"
    assert config.api_key == "lk_secret"
    assert config.tenant_id == "desk"

    monkeypatch.setenv("PESTO_STDIO_AUTH", "key")
    assert stdio_auth_from_env().mode == "key"
    monkeypatch.delenv("PESTO_API_KEY", raising=False)
    with pytest.raises(StdioAuthError, match="PESTO_API_KEY"):
        stdio_auth_from_env()

    monkeypatch.setenv("PESTO_STDIO_AUTH", "off")
    with pytest.raises(StdioAuthError, match="local"):
        stdio_auth_from_env()


async def test_stdio_key_lookup_reports_binding_without_echoing_the_secret():
    secret = "lk_secret"
    store = AsyncMock()
    store.lookup_api_key = AsyncMock(return_value=("tenant-a", 7, 30, "rover"))
    identity = await authenticate_stdio(
        store, StdioAuthConfig(mode="key", api_key=secret, tenant_id=None)
    )
    assert identity.tenant_id == "tenant-a"
    assert identity.api_key_id == 7
    assert identity.bound_agent_id == "rover"
    assert identity.rpm_limit == 30
    assert store.lookup_api_key.await_args.args == (hash_api_key(secret),)
    assert secret not in store.lookup_api_key.await_args.args[0]

    store.lookup_api_key = AsyncMock(return_value=None)
    with pytest.raises(StdioAuthError, match="invalid PESTO_API_KEY") as exc:
        await authenticate_stdio(
            store, StdioAuthConfig(mode="key", api_key=secret, tenant_id=None)
        )
    assert secret not in str(exc.value)

    store.lookup_api_key = AsyncMock(return_value=("tenant-a", 7, None, None))
    with pytest.raises(StdioAuthError, match="does not match"):
        await authenticate_stdio(
            store, StdioAuthConfig(mode="key", api_key=secret, tenant_id="other")
        )


async def test_stdio_bound_key_uses_its_agent_and_rejects_another():
    import pesto_server.stdio as stdio

    calls = []
    base = AsyncMock()
    base.add = AsyncMock()
    pool = AsyncMock()
    pool.get = lambda tid, aid="default": calls.append((tid, aid)) or base
    store = AsyncMock()
    store.log_usage = AsyncMock()
    store.count_recent_requests = AsyncMock(return_value=0)
    previous = stdio._state
    stdio._state = {
        "store": store,
        "pool": pool,
        "config": ServerConfig(database_url="test://"),
        "tenant_id": "stdio-tenant",
        "api_key_id": 4,
        "bound_agent_id": "agent-a",
        "rpm_limit": None,
    }
    try:
        mcp = stdio._build_mcp()
        with pytest.raises(ToolError, match="agent-b"):
            await mcp.call_tool(
                "add_memory", {"content": "spoofed", "agent_id": "agent-b"}
            )
        assert calls == []
        base.add.assert_not_awaited()

        await mcp.call_tool("add_memory", {"content": "mine"})
        assert calls == [("stdio-tenant", "agent-a")]
        base.add.assert_awaited()

        store.count_recent_requests = AsyncMock(return_value=60)
        calls.clear()
        with pytest.raises(ToolError, match="Rate limit"):
            await mcp.call_tool("add_memory", {"content": "over budget"})
        assert calls == []
    finally:
        stdio._state = previous


async def test_stdio_local_and_admin_state_may_name_any_agent():
    import pesto_server.stdio as stdio

    calls = []
    base = AsyncMock()
    base.add = AsyncMock()
    pool = AsyncMock()
    pool.get = lambda tid, aid="default": calls.append((tid, aid)) or base
    store = AsyncMock()
    store.log_usage = AsyncMock()
    previous = stdio._state
    stdio._state = {
        "store": store,
        "pool": pool,
        "tenant_id": "local-tenant",
    }
    try:
        mcp = stdio._build_mcp()
        await mcp.call_tool(
            "add_memory", {"content": "anywhere", "agent_id": "agent-b"}
        )
        stdio._state = {
            "store": store,
            "pool": pool,
            "tenant_id": "admin-tenant",
            "api_key_id": None,
            "bound_agent_id": None,
        }
        await mcp.call_tool("add_memory", {"content": "admin", "agent_id": "agent-c"})
        assert calls == [
            ("local-tenant", "agent-b"),
            ("admin-tenant", "agent-c"),
        ]
    finally:
        stdio._state = previous


DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


async def test_stdio_api_key_uses_the_database_binding():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL (or PESTO_DATABASE_URL) not set")
    pytest.importorskip("psycopg")
    pytest.importorskip("pgvector")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    store = PostgresMemoryStore(connection_string=DATABASE_URL)
    await store.setup()
    tenant = f"stdio_auth_{uuid.uuid4().hex[:8]}"
    raw_key = "lk_" + secrets.token_urlsafe(32)
    try:
        await store.create_api_key(
            tenant, hash_api_key(raw_key), "bound", agent_id="rover"
        )
        identity = await authenticate_stdio(
            store, StdioAuthConfig(mode="key", api_key=raw_key)
        )
        assert identity.tenant_id == tenant
        assert identity.bound_agent_id == "rover"
        assert identity.api_key_id is not None

        admin = "lk_" + secrets.token_urlsafe(32)
        await store.create_api_key(tenant, hash_api_key(admin), "admin", agent_id=None)
        admin_identity = await authenticate_stdio(
            store, StdioAuthConfig(mode="key", api_key=admin, tenant_id=tenant)
        )
        assert admin_identity.bound_agent_id is None
        assert admin_identity.tenant_id == tenant

        with pytest.raises(StdioAuthError, match="does not match"):
            await authenticate_stdio(
                store,
                StdioAuthConfig(mode="key", api_key=raw_key, tenant_id="other"),
            )
        with pytest.raises(StdioAuthError, match="invalid") as missing:
            await authenticate_stdio(
                store, StdioAuthConfig(mode="key", api_key="lk_not-a-real-key")
            )
        assert raw_key not in str(missing.value)

        assert await store.revoke_api_key(identity.api_key_id) is True
        with pytest.raises(StdioAuthError, match="invalid"):
            await authenticate_stdio(
                store, StdioAuthConfig(mode="key", api_key=raw_key)
            )
    finally:
        await store.close()
