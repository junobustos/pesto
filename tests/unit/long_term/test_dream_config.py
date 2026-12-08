"""DreamConfig validation (PR #61 review): forgetting tunables are guarded at
construction so a bad value fails loudly instead of silently demoting (or
never demoting) a tenant's memories."""

from __future__ import annotations

import pytest

from pesto_core.long_term.consolidation import DreamConfig


def test_defaults_are_valid():
    DreamConfig()  # must not raise


@pytest.mark.parametrize(
    "kwargs",
    [
        {"dormancy_threshold": 0.0},
        {"dormancy_threshold": 1.0},
        {"dormancy_percentile": 0.0},
        {"dormancy_percentile": 1.0},
        # ceiling is a percentile-mode knob — validated when the mode is on
        {"dormancy_percentile": 0.25, "dormancy_percentile_ceiling": 0.2},
        {"dormancy_percentile": 0.25, "dormancy_percentile_ceiling": 1.5},
        {"gate_min_pass_ratio": 0.0},
        {"gate_min_pass_ratio": 1.1},
        {"min_cluster_size": 1},  # single-memory "consolidation" is copying
        {"half_life_hours": 0.0},
    ],
)
def test_invalid_values_raise(kwargs):
    with pytest.raises(ValueError):
        DreamConfig(**kwargs)


def test_percentile_none_disables_adaptive_mode():
    cfg = DreamConfig(dormancy_percentile=None)
    assert cfg.dormancy_percentile is None


def test_strict_fixed_threshold_valid_when_percentile_disabled():
    """The ceiling only bounds percentile-mode flagging (its own docstring);
    with the feature off, an operator raising the fixed cutoff must not be
    forced to also tune an unused knob."""
    cfg = DreamConfig(dormancy_threshold=0.6)
    assert cfg.dormancy_threshold == 0.6
