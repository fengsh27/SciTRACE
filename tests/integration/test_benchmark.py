"""Acceptance criteria for M1: recall >= 0.95, precision >= 0.90, zero findings on clean bundles."""

from __future__ import annotations

from pathlib import Path

import pytest

from scitrace.bench.evaluate import run_benchmark
from scitrace.config import load_settings


@pytest.mark.integration
def test_m1_acceptance(tmp_path: Path) -> None:
    result = run_benchmark(tmp_path / "bench", load_settings(environ={}), n_bundles=4, seed=100)
    assert result.clean_findings == 0, result.false_positives
    for det, s in result.per_detector.items():
        if s.tp + s.fn == 0:
            continue  # secondary detector (e.g. rng_screen) with no anomaly of its own
        assert s.recall is not None and s.recall >= 0.95, (det, s, result.missed)
        assert s.precision is not None and s.precision >= 0.90, (det, s, result.false_positives)
