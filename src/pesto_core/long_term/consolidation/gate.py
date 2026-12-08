"""One active dream pass per process across HTTP, MCP and scheduled sweeps."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from uuid import uuid4


@dataclass(frozen=True)
class DreamReservation:
    tenant_id: str
    run_id: str


_lock = Lock()
_active: DreamReservation | None = None


def reserve(tenant_id: str) -> tuple[DreamReservation | None, DreamReservation | None]:
    global _active
    with _lock:
        if _active is not None:
            return None, _active
        reservation = DreamReservation(tenant_id, str(uuid4()))
        _active = reservation
        return reservation, None


def owns(reservation: DreamReservation) -> bool:
    with _lock:
        return _active is reservation


def release(reservation: DreamReservation) -> None:
    global _active
    with _lock:
        if _active is reservation:
            _active = None
