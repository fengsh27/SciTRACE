"""Bundle manifest: what was received, its checksums, and what the audit can cover."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

FileKind = Literal[
    "manuscript",
    "supplementary_pdf",
    "supplementary_image",
    "supplementary_other",
    "source_data",
    "bundle_config",
    "other",
]


class FileEntry(BaseModel):
    path: str = Field(description="Path relative to the bundle root, POSIX separators")
    sha256: str
    bytes: int
    kind: FileKind
    pages: int | None = Field(default=None, description="PDF page count")
    sheets: list[str] | None = Field(default=None, description="Workbook sheet names")
    note: str | None = None


class Coverage(BaseModel):
    """Counts of assessable units. Zero in a category means that module reports UNASSESSABLE."""

    files_by_kind: dict[str, int] = Field(default_factory=dict)
    pdf_pages: int = 0
    workbooks: int = 0
    sheets: int = 0
    csv_files: int = 0
    images: int = 0


class Manifest(BaseModel):
    schema_version: Literal["1"] = "1"
    bundle_id: str = Field(description="First 16 hex digits of the SHA-256 over all file hashes")
    bundle_path: str
    created_at: datetime
    files: list[FileEntry]
    tool_versions: dict[str, str] = Field(default_factory=dict)
    coverage: Coverage = Field(default_factory=Coverage)
    notes: list[str] = Field(default_factory=list, description="Non-fatal observations")

    def by_kind(self, kind: FileKind) -> list[FileEntry]:
        return [f for f in self.files if f.kind == kind]
