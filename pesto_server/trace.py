"""Always-on stderr trace emission (LIT-039).

One JSON line per MCP tool call, written unconditionally to stderr from
``tool_impls.py`` — both transports (HTTP and stdio) inherit it from the shared
impls. This is the live-observation channel (operator terminal, LIT-040 demo);
the queryable audit trail lives in Postgres (``add_events`` +
``query_logs``/``retrieval_results``).

Emission is best-effort and side-effect-free: it never raises and never alters
tool responses. Deep pipeline detail (per-domain activation scores, voting)
deliberately stays out of stderr — it belongs where it can be queried.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime


def emit_trace(
    tool: str,
    *,
    tenant_id: str,
    agent_id: str,
    namespace_id: str | None,
    session_id: str | None,
    duration_ms: int,
    **fields: object,
) -> None:
    """Write one ``pesto.<tool>`` JSON event line to stderr. Never raises."""
    try:
        event = {
            "event": f"pesto.{tool}",
            "timestamp": datetime.now(UTC).isoformat(),
            "tenant_id": tenant_id,
            "agent_id": agent_id,
            "namespace_id": namespace_id,
            "session_id": session_id,
            "duration_ms": duration_ms,
            **fields,
        }
        print(json.dumps(event, default=str), file=sys.stderr, flush=True)
    except Exception:
        pass
