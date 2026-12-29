"""X-Pesto-Namespace fills omitted MCP namespace_id arguments."""

import json

import pytest
from fastapi import HTTPException

from pesto_server.auth import (
    default_namespace_from_header,
    prepare_default_namespace_mcp_body,
)

_NS = "11111111-1111-1111-1111-111111111111"


def _call(name: str, arguments: dict | None) -> bytes:
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }
    return json.dumps(payload).encode()


def test_header_accepts_a_uuid_and_rejects_other_values():
    assert default_namespace_from_header(None) is None
    assert default_namespace_from_header("  ") is None
    assert default_namespace_from_header(_NS) == _NS
    with pytest.raises(HTTPException) as exc:
        default_namespace_from_header("notes")
    assert exc.value.status_code == 422


def test_omitted_namespace_is_filled_for_memory_tools():
    filled = json.loads(
        prepare_default_namespace_mcp_body(_call("add_memory", {"content": "x"}), _NS)
    )
    assert filled["params"]["arguments"]["namespace_id"] == _NS
    kept = json.loads(
        prepare_default_namespace_mcp_body(
            _call("search_memory", {"query": "x", "namespace_id": "other"}),
            _NS,
        )
    )
    assert kept["params"]["arguments"]["namespace_id"] == "other"


def test_tools_without_namespace_are_unchanged():
    original = _call("list_namespaces", {})
    assert prepare_default_namespace_mcp_body(original, _NS) == original
