"""The public example must only delete IDs from its own generated scope."""

import argparse

import httpx
import pytest

from examples.first_memory import local_url, try_memory


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "http://example.com",
        "http://localhost.evil.test",
        "http://user:password@localhost",
        "http://localhost/path",
        "http://localhost?query=1",
        "file:///tmp/example",
    ],
)
def test_rejects_nonlocal_or_credentialed_urls(url):
    with pytest.raises(argparse.ArgumentTypeError):
        local_url(url)


@pytest.mark.parametrize(
    "url", ["http://localhost:8080", "http://127.0.0.1", "http://[::1]"]
)
def test_accepts_loopback_urls(url):
    assert local_url(url) == url


@pytest.mark.parametrize("search_fails", [False, True])
async def test_only_this_examples_memory_is_deleted(search_fails):
    import json

    agent = None
    deleted = []

    def handle(request):
        nonlocal agent
        path = request.url.path
        if request.method == "POST":
            assert path == "/memories"
            agent = json.loads(request.content)["agent_id"]
            assert agent.startswith("pesto-example-")
            return httpx.Response(202, json={"queued": True})
        assert request.url.params["agent_id"] == agent
        if request.method == "DELETE":
            assert path == "/memories/42"
            deleted.append(42)
            return httpx.Response(200, json={"deleted": 42})
        if path == "/memories/search":
            return httpx.Response(
                503 if search_fails else 200,
                json=[{"id": 42, "text": "The notebook is in the tool shed."}],
            )
        assert path == "/memories"
        return httpx.Response(200, json=[{"id": 42, "text": "Example"}])

    async with httpx.AsyncClient(
        base_url="http://localhost:8080", transport=httpx.MockTransport(handle)
    ) as client:
        if search_fails:
            with pytest.raises(httpx.HTTPStatusError):
                await try_memory(client)
        else:
            await try_memory(client)
    assert deleted == [42]
