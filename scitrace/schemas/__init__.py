"""Pydantic data model shared by every stage (design doc section 3)."""

from scitrace.schemas.cells import Block, CellRow, CellTableMeta
from scitrace.schemas.document import (
    Caption,
    CitationContext,
    Document,
    EmbeddedImage,
    ParsedRef,
    Reference,
    Section,
)
from scitrace.schemas.evidence import EvidenceMap, EvidenceRow
from scitrace.schemas.findings import (
    EngineResult,
    Finding,
    Location,
    QuantitativeEvidence,
)
from scitrace.schemas.manifest import Coverage, FileEntry, FileKind, Manifest

__all__ = [
    "Block",
    "Caption",
    "CellRow",
    "CellTableMeta",
    "CitationContext",
    "Coverage",
    "Document",
    "EmbeddedImage",
    "EngineResult",
    "EvidenceMap",
    "EvidenceRow",
    "FileEntry",
    "FileKind",
    "Finding",
    "Location",
    "Manifest",
    "ParsedRef",
    "QuantitativeEvidence",
    "Reference",
    "Section",
]
