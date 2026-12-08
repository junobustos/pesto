"""Consolidation & forgetting — the dream worker (ADR-015 Phase 2).

Public surface:
- ``Dreamer`` — orchestrates an idle-time dream pass (NREM consolidation + REM
  link discovery) for one tenant/scope.
- ``DreamConfig`` — tunables (dormancy threshold, gate strictness, per-run caps).
- ``DreamReport`` — what a pass did (gists created, memories demoted, links
  added, clusters skipped by the replay gate).
- ``run_sweep`` / ``SweepReport`` — tenant × scope iteration for the scheduled
  sweep (ADR-016), janitor included.
- ``clean_stale_dream_runs`` / ``JanitorReport`` — orphan-gist cleanup for
  crashed passes.
"""

from .config import DreamConfig
from .dreamer import Dreamer
from .janitor import JanitorReport, clean_stale_dream_runs
from .report import DreamReport
from .sweep import SweepReport, run_sweep

__all__ = [
    "Dreamer",
    "DreamConfig",
    "DreamReport",
    "JanitorReport",
    "clean_stale_dream_runs",
    "SweepReport",
    "run_sweep",
]
