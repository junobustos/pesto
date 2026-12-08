"""Local stdio lifecycle must not move async resources across event loops."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from pesto_server import stdio


@pytest.mark.parametrize("failure", [None, "transport", "drain"])
def test_stdio_uses_one_loop_and_closes_resources(monkeypatch, failure):
    loops = []
    events = []

    async def drain():
        loops.append(asyncio.get_running_loop())
        events.append("drain")
        if failure == "drain":
            raise RuntimeError("synthetic drain failure")

    async def close():
        loops.append(asyncio.get_running_loop())
        events.append("close")

    state = SimpleNamespace(
        store=SimpleNamespace(close=AsyncMock(side_effect=close)),
        pool=SimpleNamespace(aclose=AsyncMock(side_effect=drain)),
        config=SimpleNamespace(),
    )

    async def build():
        loops.append(asyncio.get_running_loop())
        events.append("build")
        return state

    async def run_async(*, transport):
        loops.append(asyncio.get_running_loop())
        events.append("run")
        assert transport == "stdio"
        assert stdio._get_state()["tenant_id"] == "synthetic-tenant"
        if failure == "transport":
            raise RuntimeError("synthetic transport failure")

    monkeypatch.setenv("PESTO_STDIO_AUTH", "local")
    monkeypatch.setenv("PESTO_TENANT_ID", "synthetic-tenant")
    monkeypatch.delenv("PESTO_API_KEY", raising=False)
    monkeypatch.setattr(stdio, "build_production_state", build)
    monkeypatch.setattr(
        stdio, "_build_mcp", lambda: SimpleNamespace(run_async=run_async)
    )
    monkeypatch.setattr(stdio, "_state", None)
    if failure:
        with pytest.raises(RuntimeError, match="synthetic"):
            stdio.main()
    else:
        stdio.main()
    assert events == ["build", "run", "drain", "close"]
    assert len(set(loops)) == 1
    assert stdio._state is None


def test_stdio_refuses_to_start_without_an_auth_choice(monkeypatch, capsys):
    """Missing PESTO_API_KEY and PESTO_STDIO_AUTH exits before the database."""
    monkeypatch.delenv("PESTO_API_KEY", raising=False)
    monkeypatch.delenv("PESTO_STDIO_AUTH", raising=False)

    async def build():
        raise AssertionError("database setup must not run")

    monkeypatch.setattr(stdio, "build_production_state", build)
    with pytest.raises(SystemExit) as exc:
        stdio.main()
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "PESTO_API_KEY" in err
    assert "PESTO_STDIO_AUTH=local" in err
