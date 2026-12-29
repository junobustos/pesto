"""API-key authentication and tenant context propagation.

A key is either bound to one ``agent_id`` or is a tenant-admin key
(``agent_id`` NULL, including every key created before binding). Admin keys
may act as any agent. Bound keys may act only as their agent: an omitted
``agent_id`` means that agent, and a different id is a 403.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import uuid
from typing import TYPE_CHECKING, NamedTuple

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

if TYPE_CHECKING:
    from pesto_core.long_term.store import MemoryStore


_tenant_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("tenant_id")
_api_key_id_var: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "api_key_id", default=None
)
_UNSET_BOUND_AGENT = object()
_bound_agent_id_var: contextvars.ContextVar[str | None | object] = (
    contextvars.ContextVar("bound_agent_id", default=_UNSET_BOUND_AGENT)
)

_AGENT_ID_MAX = 255


class ApiKeyRecord(NamedTuple):
    tenant_id: str
    api_key_id: int
    rpm_limit: int | None
    agent_id: str | None = None


class AgentBindingError(Exception):
    """The requested agent_id does not match the key's binding."""

    def __init__(self, bound: str, requested: str):
        self.bound = bound
        self.requested = requested
        super().__init__(
            f"API key is bound to agent '{bound}' and cannot act as agent '{requested}'"
        )


def _coerce_api_key(result: tuple) -> ApiKeyRecord:
    """Accept the store's 4-tuple, or a legacy 3-tuple (unbound admin key)."""
    agent_id = result[3] if len(result) > 3 else None
    if isinstance(agent_id, str):
        agent_id = agent_id.strip() or None
    else:
        agent_id = None
    return ApiKeyRecord(result[0], result[1], result[2], agent_id)


def hash_api_key(api_key: str) -> str:
    """SHA-256 hex digest stored as ``api_keys.key_hash``."""
    return hashlib.sha256(api_key.encode()).hexdigest()


async def lookup_api_key_record(
    store: "MemoryStore",
    api_key: str,
) -> ApiKeyRecord | None:
    """Resolve a raw API key. None when it is unknown or revoked."""
    result = await store.lookup_api_key(hash_api_key(api_key))
    if result is None:
        return None
    return _coerce_api_key(result)


async def authenticate(
    request: Request,
    store: "MemoryStore",
) -> ApiKeyRecord:
    """Validate X-API-Key. ``agent_id`` is None for a tenant-admin key."""
    api_key = request.headers.get("X-API-Key")
    if not api_key:
        raise HTTPException(status_code=401, detail="Missing X-API-Key")
    record = await lookup_api_key_record(store, api_key)
    if record is None:
        raise HTTPException(status_code=401, detail="Invalid API key")
    return record


def get_current_tenant_id() -> str:
    """Read tenant_id set by auth middleware. Raises LookupError if unset."""
    return _tenant_id_var.get()


def get_current_api_key_id() -> int | None:
    """Read api_key_id set by auth middleware. Returns None if unset."""
    return _api_key_id_var.get()


def get_bound_agent_id() -> str | None:
    """Agent this key is bound to, or None for a tenant-admin key."""
    bound = _bound_agent_id_var.get()
    if bound is _UNSET_BOUND_AGENT:
        raise RuntimeError("Agent binding was read outside an authenticated context")
    if bound is not None and not isinstance(bound, str):
        raise RuntimeError("Invalid authenticated agent binding")
    return bound


def clean_agent_id(requested: str | None) -> str | None:
    """Strip an agent id. Blank becomes None. Over-long ids are 422."""
    if requested is None:
        return None
    if not isinstance(requested, str):
        raise HTTPException(status_code=422, detail="agent_id must be a string")
    requested = requested.strip()
    if not requested:
        return None
    if len(requested) > _AGENT_ID_MAX:
        raise HTTPException(
            status_code=422,
            detail=f"agent_id must be at most {_AGENT_ID_MAX} characters",
        )
    return requested


def resolve_agent_id(requested: str | None, bound: str | None) -> str:
    """Return the agent a request may act as.

    Unbound (tenant-admin) keys: ``requested``, or ``default`` when omitted.
    Bound keys: the bound agent when ``requested`` is omitted or equal to it.
    """
    requested = clean_agent_id(requested)
    if bound is None:
        return requested or "default"
    if requested is None or requested == bound:
        return bound
    raise AgentBindingError(bound, requested)


def require_acting_agent(requested: str | None) -> str:
    """Resolve ``requested`` against the authenticated key, or raise 403."""
    try:
        return resolve_agent_id(requested, get_bound_agent_id())
    except AgentBindingError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


_NAMESPACE_TOOLS = frozenset(
    {
        "add_memory",
        "search_memory",
        "add_documents",
        "add_memories_batch",
        "dream",
        "create_topic",
        "rename_topic",
        "set_topic_dream_policy",
        "set_topic_gist",
        "rebuild_topic_gist",
        "get_topic",
        "list_topics",
        "pin_topic",
        "unpin_topic",
    }
)


def default_namespace_from_header(value: str | None) -> str | None:
    """Return a namespace UUID from ``X-Pesto-Namespace``, or None if absent.

    Raises HTTPException 422 when the header is present and not a UUID.
    """
    if value is None:
        return None
    namespace_id = value.strip()
    if not namespace_id:
        return None
    try:
        uuid.UUID(namespace_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="X-Pesto-Namespace must be a namespace id"
        ) from exc
    return namespace_id


def prepare_default_namespace_mcp_body(body: bytes, namespace_id: str) -> bytes:
    """Fill omitted MCP ``namespace_id`` arguments from the connect header.

    A tool call that already names a namespace is left unchanged. Tools that
    do not take ``namespace_id`` are left unchanged. Non-JSON bodies are left
    untouched.
    """
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return body
    messages = payload if isinstance(payload, list) else [payload]
    if isinstance(payload, list):
        if not all(isinstance(item, dict) for item in messages):
            return body
    elif not isinstance(payload, dict):
        return body

    changed = False
    for message in messages:
        if message.get("method") != "tools/call":
            continue
        params = message.get("params")
        if params is None:
            params = {}
            message["params"] = params
            changed = True
        if not isinstance(params, dict):
            continue
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
            params["arguments"] = arguments
            changed = True
        if not isinstance(arguments, dict):
            continue
        tool_name = params.get("name")
        if tool_name not in _NAMESPACE_TOOLS:
            continue
        current = arguments.get("namespace_id")
        if current is None or (isinstance(current, str) and not current.strip()):
            arguments["namespace_id"] = namespace_id
            changed = True
    if not changed:
        return body
    return json.dumps(payload).encode()


def prepare_bound_mcp_body(body: bytes, bound: str) -> bytes | JSONResponse:
    """Reject a mismatched MCP ``agent_id`` with 403, and fill omissions.

    Returns the original body when nothing changed, replacement bytes when
    the bound agent was filled in, or a JSON response to send immediately.
    Non-JSON bodies are left untouched (the MCP parser will reject them).
    """
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return body
    messages = payload if isinstance(payload, list) else [payload]
    if isinstance(payload, list):
        if not all(isinstance(item, dict) for item in messages):
            return body
    elif not isinstance(payload, dict):
        return body

    changed = False
    for message in messages:
        if message.get("method") != "tools/call":
            continue
        params = message.get("params")
        if params is None:
            params = {}
            message["params"] = params
            changed = True
        if not isinstance(params, dict):
            continue
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
            params["arguments"] = arguments
            changed = True
        if not isinstance(arguments, dict):
            continue
        if "agent_id" not in arguments or arguments["agent_id"] is None:
            arguments["agent_id"] = bound
            changed = True
            continue
        requested = arguments["agent_id"]
        if isinstance(requested, str) and requested.strip() == "":
            arguments["agent_id"] = bound
            changed = True
            continue
        if not isinstance(requested, str):
            return JSONResponse(
                status_code=422, content={"detail": "agent_id must be a string"}
            )
        requested = requested.strip()
        if len(requested) > _AGENT_ID_MAX:
            return JSONResponse(
                status_code=422,
                content={
                    "detail": f"agent_id must be at most {_AGENT_ID_MAX} characters"
                },
            )
        if requested != bound:
            return JSONResponse(
                status_code=403,
                content={"detail": str(AgentBindingError(bound, requested))},
            )
        if arguments["agent_id"] != requested:
            arguments["agent_id"] = requested
            changed = True
    if not changed:
        return body
    return json.dumps(payload).encode()
