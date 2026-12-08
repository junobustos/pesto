"""Integration tests for LocalLLMClient against a live local server.

Skip unless PESTO_LLM_BASE_URL and PESTO_LLM_MODEL point at a running
OpenAI-compatible server (Ollama, vLLM, llama.cpp, LM Studio) — safe for
CI without one.
"""

import json
import os

import httpx
import pytest

from pesto_core.llm import LocalLLMClient

pytestmark = pytest.mark.skipif(
    not (os.environ.get("PESTO_LLM_BASE_URL") and os.environ.get("PESTO_LLM_MODEL")),
    reason="PESTO_LLM_BASE_URL / PESTO_LLM_MODEL not set — no local LLM server",
)

_UNREACHABLE = (httpx.ConnectError, httpx.ConnectTimeout)


async def test_generate_live() -> None:
    client = LocalLLMClient()
    try:
        text = await client.generate(
            "Reply with the single word: pong", temperature=0.0
        )
    except _UNREACHABLE:
        pytest.skip("local LLM server not reachable")
    assert text.strip()


async def test_generate_with_response_schema_live() -> None:
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
    }
    client = LocalLLMClient()
    try:
        text = await client.generate(
            "What color is the sky on a clear day? Respond as JSON.",
            temperature=0.0,
            response_schema=schema,
        )
    except _UNREACHABLE:
        pytest.skip("local LLM server not reachable")
    assert "answer" in json.loads(text)
