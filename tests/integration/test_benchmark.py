"""Acceptance: recall >= 0.95 (copy-move >= 0.75), precision >= 0.90, zero findings on clean bundles."""

from __future__ import annotations

from pathlib import Path

import pytest

from scitrace.bench.evaluate import run_benchmark
from scitrace.config import load_settings


@pytest.mark.integration
def test_m1_acceptance(tmp_path: Path) -> None:
    result = run_benchmark(tmp_path / "bench", load_settings(environ={}), n_bundles=4, seed=100)
    assert result.clean_findings == 0, result.false_positives
    # copy-move on small synthetic patches (55-100 px) is the one detector below 0.95 recall
    floors = {"image_copy_move": 0.75}
    for det, s in result.per_detector.items():
        if s.tp + s.fn == 0:
            continue  # secondary detector (e.g. rng_screen) with no anomaly of its own
        assert s.recall is not None and s.recall >= floors.get(det, 0.95), (det, s, result.missed)
        assert s.precision is not None and s.precision >= 0.90, (det, s, result.false_positives)
