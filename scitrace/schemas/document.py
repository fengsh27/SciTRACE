"""Parsed manuscript: sections, captions, embedded images, references, citation contexts."""

from __future__ import annotations

from pydantic import BaseModel, Field


class Section(BaseModel):
    id: str
    title: str
    text: str
    page_spans: list[tuple[int, int]] = Field(default_factory=list)


class Caption(BaseModel):
    fig_id: str = Field(description="e.g. Fig1, FigS2, Table1")
    text: str
    panel_labels: list[str] = Field(default_factory=list)
    page: int | None = None


class EmbeddedImage(BaseModel):
    id: str
    page: int
    bbox: tuple[float, float, float, float]
    path: str
    width: int
    height: int
    colorspace: str | None = None
    fig_id: str | None = None
    source_file: str | None = Field(
        default=None, description="Manuscript file the pixels came from"
    )


class ParsedRef(BaseModel):
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    title: str | None = None
    journal: str | None = None
    volume: str | None = None
    pages: str | None = None
    doi: str | None = None
    pmid: str | None = None
    url: str | None = None


class Reference(BaseModel):
    index: int
    raw: str
    parsed: ParsedRef | None = None
    doi: str | None = None
    pmid: str | None = None
    openalex_id: str | None = None


class CitationContext(BaseModel):
    id: str
    ref_indices: list[int]
    sentence: str
    section_id: str
    page: int | None = None
    claim_text: str | None = None


class Document(BaseModel):
    source_path: str
    format: str = Field(default="pdf", description="pdf | jats | docx")
    secondary_sources: list[str] = Field(
        default_factory=list, description="Other manuscript files merged in, e.g. a PDF for images"
    )
    sections: list[Section] = Field(default_factory=list)
    captions: list[Caption] = Field(default_factory=list)
    images: list[EmbeddedImage] = Field(default_factory=list)
    references: list[Reference] = Field(default_factory=list)
    citations: list[CitationContext] = Field(default_factory=list)
