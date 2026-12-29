"""Format dispatcher for manuscripts: PDF, JATS XML, DOCX, all producing one Document.

When a bundle holds several formats, the most structured one is primary (XML, then DOCX, then
PDF) and the PDF is still parsed for its embedded images, which the others lack or reference
only by name.
"""

from __future__ import annotations

from pathlib import Path

from scitrace.ingest.docx import parse_docx
from scitrace.ingest.jats import parse_jats
from scitrace.ingest.pdf import parse_pdf
from scitrace.schemas.document import Document
from scitrace.schemas.manifest import Manifest

PRIORITY = {".xml": 0, ".nxml": 0, ".docx": 1, ".pdf": 2}


def parse_manuscript(
    path: Path | str, out_dir: Path | str, media_dirs: list[Path] | None = None
) -> Document:
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".pdf":
        return parse_pdf(path, out_dir)
    if ext in (".xml", ".nxml"):
        return parse_jats(path, out_dir, media_dirs)
    if ext == ".docx":
        return parse_docx(path, out_dir)
    raise ValueError(f"unsupported manuscript format: {path.name}")


def parse_bundle_manuscript(
    audit_dir: Path | str, manifest: Manifest, *, prefer: str | None = None
) -> Document:
    audit = Path(audit_dir)
    entries = manifest.by_kind("manuscript")
    if not entries:
        raise FileNotFoundError("manifest lists no manuscript")

    def locate(rel: str) -> Path:
        p = audit / "originals" / rel
        return p if p.exists() else Path(manifest.bundle_path) / rel

    files = sorted(
        (locate(e.path) for e in entries), key=lambda p: PRIORITY.get(p.suffix.lower(), 9)
    )
    if prefer:
        preferred = [p for p in files if p.suffix.lower().lstrip(".") == prefer.lower()]
        if not preferred:
            raise FileNotFoundError(f"no manuscript in format {prefer}")
        files = preferred + [p for p in files if p not in preferred]
    primary = files[0]
    media_dirs = [
        audit / "originals" / "supplementary",
        Path(manifest.bundle_path) / "supplementary",
    ]
    out = audit / "parsed"
    document = parse_manuscript(primary, out, media_dirs)
    pdfs = [p for p in files[1:] if p.suffix.lower() == ".pdf"]
    if pdfs:
        # the PDF holds the embedded rasters, usually at higher resolution than publisher JPGs
        pdf_doc = parse_pdf(pdfs[0], out)
        if pdf_doc.images:
            have = {im.path for im in document.images if im.path}
            document.images = [im for im in document.images if im.path] + [
                im for im in pdf_doc.images if im.path not in have
            ]
            document.secondary_sources.append(str(pdfs[0]))
    (out / "document.json").write_text(document.model_dump_json(indent=2))
    return document


def summarize(document: Document, *, n_examples: int = 3) -> str:
    lines = [f"source: {document.source_path} ({document.format})"]
    for s in document.secondary_sources:
        lines.append(f"  + images from {s}")
    lines.append(f"\nsections ({len(document.sections)}):")
    for s in document.sections:
        page = f"p{s.page_spans[0][0]}" if s.page_spans else "   "
        lines.append(f"  {s.id:<26} {page:<5} {len(s.text.split()):>6} words")
    lines.append(f"\ncaptions ({len(document.captions)}):")
    for c in document.captions:
        page = f"p{c.page}" if c.page else "  "
        lines.append(
            f"  {c.fig_id:<8} {page:<4} panels {''.join(c.panel_labels) or '-':<8} {c.text[:90]}"
        )
    lines.append(f"\nimages ({len(document.images)}):")
    for im in document.images:
        page = f"p{im.page}" if im.page else "  "
        lines.append(
            f"  {im.id:<12} {page:<4} {im.width}x{im.height}  "
            f"{str(im.colorspace or '?')[:18]:<18} -> {im.fig_id or '-'}"
        )
    n_parsed = sum(1 for r in document.references if r.parsed)
    n_doi = sum(1 for r in document.references if r.doi)
    lines.append(f"\nreferences ({len(document.references)}), parsed {n_parsed}, with DOI {n_doi}:")
    for r in document.references[:n_examples] + document.references[-1:]:
        lines.append(f"  [{r.index}] {r.raw[:110]}")
        if r.parsed:
            p = r.parsed
            more = " ..." if len(p.authors) > 2 else ""
            lines.append(
                f"       -> {p.authors[:2]}{more} | {p.year} | {(p.title or '')[:60]} | "
                f"{p.journal} {p.volume} {p.pages}"
            )
    distinct = len({i for c in document.citations for i in c.ref_indices})
    lines.append(
        f"\ncitation contexts ({len(document.citations)}), covering {distinct} distinct references:"
    )
    for c in document.citations[:n_examples]:
        lines.append(f"  {c.id} refs {c.ref_indices} [{c.section_id}] {c.sentence[:140]}")
    return "\n".join(lines)
