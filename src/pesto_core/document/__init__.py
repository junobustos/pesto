"""Document ingestion (ADR-009).

Parsing (file bytes -> text) runs at the request edge; the recursive
decomposition that turns a document into a gist->detail tree of reference frames
runs inside the durable inbox worker, one level per claim, via self-enqueuing.

This package owns the policy/orchestration that sits *outside* the memory core:
parsers and the decomposition step. Persistence and the worker loop live in
``long_term`` / ``short_term``.
"""

from .decompose import SplitResult, StepResult, decompose_step
from .fragments import looks_fragmentary

__all__ = ["SplitResult", "StepResult", "decompose_step", "looks_fragmentary"]
