"""Shared helpers for deterministic engines."""

from __future__ import annotations

import hashlib
import json
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from scitrace.schemas.findings import EngineResult, Location


def stable_id(prefix: str, *parts: Any) -> str:
    digest = hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()
    return f"{prefix}-{digest[:12]}"


@contextmanager
def timed():
    t0 = time.perf_counter()
    box: dict[str, float] = {}
    try:
        yield box
    finally:
        box["runtime_s"] = round(time.perf_counter() - t0, 4)


def make_result(
    engine: str,
    version: str,
    params: dict[str, Any],
    inputs: list[Location],
    outputs: dict[str, Any],
    *,
    n_comparisons_tested: int | None = None,
    runtime_s: float | None = None,
) -> EngineResult:
    return EngineResult(
        result_id=stable_id(engine, params, [i.model_dump() for i in inputs], outputs),
        engine=engine,
        version=version,
        params=params,
        inputs=inputs,
        outputs=outputs,
        n_comparisons_tested=n_comparisons_tested,
        runtime_s=runtime_s,
        created_at=datetime.now(UTC),
    )
