"""Shared result shapes for the four memory systems."""

from __future__ import annotations

from typing import Protocol


class SystemUnavailableError(RuntimeError):
    """The system could not be started. The message is the evidence."""


class MemorySystem(Protocol):
    name: str
    supports_links: bool
    supports_archive: bool

    async def setup(self) -> None: ...

    async def run_case(self, case: dict) -> dict: ...

    async def aclose(self) -> None: ...
