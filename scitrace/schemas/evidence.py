"""Light evidence map (design doc S9)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

EvidenceKind = Literal[
    "caption_sheet", "shared_control", "derived_var", "simulated_var", "sample_size"
]
EvidenceStatus = Literal["confirmed", "inferred", "unresolved"]


class EvidenceRow(BaseModel):
    kind: EvidenceKind
    fig_id: str | None = None
    panel: str | None = None
    file: str | None = None
    sheet: str | None = None
    range: str | None = None
    text: str = Field(description="Verbatim span from the manuscript that supports the row")
    status: EvidenceStatus
    rationale: str = ""


class EvidenceMap(BaseModel):
    rows: list[EvidenceRow] = Field(default_factory=list)
