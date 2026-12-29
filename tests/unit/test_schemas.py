from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from scitrace.schemas import EngineResult, Finding, Location, QuantitativeEvidence
from scitrace.schemas.findings import C_CODES, F_CODES


def test_finding_round_trip() -> None:
    er = EngineResult(
        result_id="dup-0001",
        engine="duplication",
        version="0.1",
        outputs={"length": 8, "max_abs_diff": 0.0},
        n_comparisons_tested=12345,
        created_at=datetime.now(UTC),
    )
    f = Finding(
        finding_id="DATA-001",
        module="DATA",
        title="Identical 8-value sequence in two sheets labelled as different conditions",
        status="discrepancy",
        locations=[
            Location(file="Source_Data.xlsx", sheet="Fig1a", range="B2:B9"),
            Location(file="Source_Data.xlsx", sheet="Fig3c", range="D5:D12"),
        ],
        quantitative_evidence=[
            QuantitativeEvidence(
                values={"length": 8, "max_abs_diff": 0.0}, engine_result_id=er.result_id
            )
        ],
        severity="major",
        confidence="high",
        engine_result_ids=[er.result_id],
    )
    again = Finding.model_validate_json(f.model_dump_json())
    assert again == f
    assert again.code == "none"
    assert again.verification == "unverified"


def test_finding_id_pattern_enforced() -> None:
    with pytest.raises(ValidationError):
        Finding(
            finding_id="BAD1",
            module="DATA",
            title="x",
            status="review",
            severity="minor",
            confidence="low",
        )


def test_codes_match_plan() -> None:
    assert list(F_CODES) == ["F0", "F1", "F2", "F3", "F4"]
    assert list(C_CODES) == ["C0", "C1", "C2", "C3", "C4", "C5", "C6"]
    assert C_CODES["C5"] == "Invalid citation"
