"""Engine results and audit findings (design doc section 3; plan sections 5 and 6)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Module = Literal["DATA", "RNG", "IMG", "CIT", "MAP"]
Status = Literal["discrepancy", "review", "unassessable", "consistent"]
Verification = Literal["unverified", "confirmed_independent", "refuted", "partial"]
Severity = Literal["informational", "minor", "moderate", "major", "critical"]
Confidence = Literal["low", "moderate", "high", "confirmed"]
Code = Literal[
    "F0",
    "F1",
    "F2",
    "F3",
    "F4",
    "C0",
    "C1",
    "C2",
    "C3",
    "C4",
    "C5",
    "C6",
    "none",
]

F_CODES: dict[str, str] = {
    "F0": "No clear anomaly detected within assessed scope",
    "F1": "Distributional or precision pattern merits review",
    "F2": "Multiple blocks exhibit unexplained standardization or transformation relationships",
    "F3": "Strong underlying sequence or generation-pattern agreement",
    "F4": "Specific computational generation hypothesis precisely matches substantial data "
    "and is independently validated",
}

C_CODES: dict[str, str] = {
    "C0": "Directly supported",
    "C1": "Indirectly supported",
    "C2": "Partially supported",
    "C3": "Unsupported",
    "C4": "Contradicted",
    "C5": "Invalid citation",
    "C6": "Unable to verify",
}


class Location(BaseModel):
    file: str | None = None
    sheet: str | None = None
    range: str | None = None
    fig_id: str | None = None
    panel: str | None = None
    image_id: str | None = None
    bbox: tuple[int, int, int, int] | None = Field(
        default=None, description="Pixel box (x0, y0, x1, y1) inside the image for image findings"
    )
    ref_index: int | None = None
    section: str | None = None
    page: int | None = None


class EngineResult(BaseModel):
    result_id: str
    engine: str
    version: str
    params: dict[str, Any] = Field(default_factory=dict)
    inputs: list[Location] = Field(default_factory=list)
    outputs: dict[str, Any] = Field(default_factory=dict)
    n_comparisons_tested: int | None = None
    runtime_s: float | None = None
    log_path: str | None = None
    created_at: datetime


class QuantitativeEvidence(BaseModel):
    """Numbers quoted in a finding. Always copied from an EngineResult, never from the LLM."""

    values: dict[str, float | int | str | None] = Field(default_factory=dict)
    engine_result_id: str


class Finding(BaseModel):
    finding_id: str = Field(pattern=r"^(DATA|RNG|IMG|CIT|MAP)-\d{3,}$")
    module: Module
    detector: str | None = Field(
        default=None, description="Deterministic detector that produced it, e.g. sequence, affine"
    )
    title: str
    status: Status
    locations: list[Location] = Field(default_factory=list)
    quantitative_evidence: list[QuantitativeEvidence] = Field(default_factory=list)
    code: Code = "none"
    verification: Verification = "unverified"
    description: str = ""
    alternative_explanations: list[str] = Field(default_factory=list)
    recommended_action: str = ""
    severity: Severity
    confidence: Confidence
    evidence_artifacts: list[str] = Field(default_factory=list)
    engine_result_ids: list[str] = Field(default_factory=list)
    llm_review: dict[str, Any] | None = Field(
        default=None,
        description="Interpreter proposal and verifier record (prose and grades; never numbers)",
    )
