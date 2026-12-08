"""Wiki upload auth, validation, and resource bounds."""

import io
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from pesto_server.app import create_app

FIXTURE = Path(__file__).resolve().parents[2] / "tests/fixtures/okf/finance"
NS = "1d4a432a-3cdf-4dd9-96a4-401b8084b726"


def archive_bytes():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for file in FIXTURE.rglob("*"):
            if file.is_file():
                archive.write(file, file.relative_to(FIXTURE).as_posix())
    return data.getvalue()


async def test_wiki_auth_validation_and_import_binding(monkeypatch):
    store = AsyncMock()
    store.lookup_api_key.return_value = ("tenant", 1, None, "alice")
    store.count_recent_requests.return_value = 0
    store.get_namespace_access.return_value = {
        "read_policy": "grant",
        "write_policy": "grant",
        "can_read": True,
        "can_write": False,
    }
    app = create_app(store=store)
    payload = archive_bytes()
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:

            async def request(path, data=None, headers=None, content=payload):
                return await client.post(
                    path,
                    headers=headers,
                    data=data or {},
                    files={"archive": ("test.zip", content, "application/zip")},
                )

            assert (await request("/wiki/validate")).status_code == 401
            headers = {"X-API-Key": "lk_test"}
            validated = await request("/wiki/validate", headers=headers)
            assert validated.status_code == 200
            assert validated.json()["okf_version"] == "0.3"
            assert validated.json()["blocking"] is False
            assert (
                await request(
                    "/wiki/import", {"namespace_id": NS, "agent_id": "bob"}, headers
                )
            ).status_code == 403
            assert (
                await request("/wiki/import", {"namespace_id": NS}, headers)
            ).status_code == 403
            monkeypatch.setenv("PESTO_MAX_WIKI_ARCHIVE_BYTES", "10")
            assert (await request("/wiki/validate", headers=headers)).status_code == 413


async def test_wiki_validation_strict_and_lenient():
    store = AsyncMock()
    store.lookup_api_key.return_value = ("tenant", 1, None, None)
    store.count_recent_requests.return_value = 0
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr(
            "note.md", "---\ntype: Note\ntitle: Note\n---\n\nSynthetic note.\n"
        )
        archive.writestr(
            "log.md", "# Wiki Log\n\n## [2026-01-06] note | Note\n- Synthetic entry.\n"
        )
    app = create_app(store=store)
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:

            async def validate(lenient):
                return await client.post(
                    "/wiki/validate",
                    headers={"X-API-Key": "lk_test"},
                    data={"lenient": str(lenient).lower()},
                    files={
                        "archive": ("test.zip", payload.getvalue(), "application/zip")
                    },
                )

            strict = await validate(False)
            lenient = await validate(True)
            assert strict.status_code == lenient.status_code == 200
            assert strict.json()["blocking"] is True
            assert lenient.json()["blocking"] is False
            assert any(
                v["rule"] == "log-date-heading" for v in strict.json()["violations"]
            )


async def test_oversized_upload_authenticates_before_reading(monkeypatch):
    monkeypatch.setenv("PESTO_MAX_WIKI_ARCHIVE_BYTES", "32")
    store = AsyncMock()
    store.lookup_api_key.return_value = ("tenant", 1, None, "alice")
    store.count_recent_requests.return_value = 0
    app = create_app(store=store)
    consumed = False

    async def chunks():
        nonlocal consumed
        consumed = True
        yield b"x" * (1024 * 1024 + 33)

    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            denied = await client.post(
                "/wiki/validate",
                content=chunks(),
                headers={"content-type": "multipart/form-data; boundary=test"},
            )
            assert denied.status_code == 401
            assert consumed is False
            store.count_recent_requests.return_value = 1000000
            rate_limited = await client.post(
                "/wiki/validate",
                content=chunks(),
                headers={
                    "X-API-Key": "lk_test",
                    "content-type": "multipart/form-data; boundary=test",
                },
            )
            assert rate_limited.status_code == 429
            assert consumed is False
            store.count_recent_requests.return_value = 0
            rejected = await client.post(
                "/wiki/validate",
                content=chunks(),
                headers={
                    "X-API-Key": "lk_test",
                    "content-type": "multipart/form-data; boundary=test",
                },
            )
            assert rejected.status_code == 413, rejected.text


async def test_wiki_serializes_requests_and_times_out(monkeypatch):
    import asyncio
    import importlib

    wiki = importlib.import_module("pesto_server.routes.wiki")
    limits = importlib.import_module("pesto_server.wiki_archive")
    store = AsyncMock()
    store.lookup_api_key.return_value = ("tenant", 1, None, "alice")
    store.count_recent_requests.return_value = 0
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_load(*args):
        started.set()
        await release.wait()
        return object()

    monkeypatch.setattr(wiki, "_load", slow_load)
    monkeypatch.setattr(wiki, "bundle_report", lambda bundle: {})
    monkeypatch.setattr(wiki, "blocking_errors", lambda bundle: [])
    app = create_app(store=store)
    headers = {"X-API-Key": "lk_test"}
    files = {"archive": ("test.zip", b"x", "application/zip")}
    async with LifespanManager(app) as manager:
        async with AsyncClient(
            transport=ASGITransport(app=manager.app), base_url="http://test"
        ) as client:
            first = asyncio.create_task(
                client.post("/wiki/validate", headers=headers, files=files)
            )
            await started.wait()
            busy = await client.post("/wiki/validate", headers=headers, files=files)
            assert busy.status_code == 429
            release.set()
            assert (await first).status_code == 200
            release.clear()
            monkeypatch.setattr(limits, "WIKI_TIMEOUT_SECONDS", 0.05)
            timed = await client.post("/wiki/validate", headers=headers, files=files)
            assert timed.status_code == 504, timed.text


async def test_worker_waits_for_thread_after_cancellation():
    import asyncio
    import importlib
    import threading

    worker = importlib.import_module("pesto_server.routes.wiki")._worker
    started = threading.Event()
    release = threading.Event()

    def blocking():
        started.set()
        release.wait(timeout=2)

    task = asyncio.create_task(worker(blocking))
    assert await asyncio.to_thread(started.wait, 1)
    task.cancel()
    await asyncio.sleep(0.01)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
