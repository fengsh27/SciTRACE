"""PDF manuscript parser (S2) on PyMuPDF: sections, captions, embedded images, references,
citation contexts. Heuristics tuned on Springer Nature layouts; anything not found is absent."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from scitrace.ingest import text as T
from scitrace.schemas.document import Caption, Document, EmbeddedImage, Section


@dataclass
class Span:
    text: str
    size: float
    flags: int
    font: str
    bbox: tuple[float, float, float, float] | None = None


@dataclass
class Unit:
    """A paragraph-like piece of text: a heading line or a block (minus heading lines)."""

    page: int
    bbox: tuple[float, float, float, float]
    text: str
    spans: list[Span]
    is_heading: bool


def _is_bold(s: Span) -> bool:
    return bool(s.flags & 16) or s.font.endswith(".B") or "bold" in s.font.lower()


def _is_superscript(s: Span, body: float, line_bbox: tuple | None = None) -> bool:
    """Small and raised. Subscripts (O2, H2O) are small but sit on the baseline."""
    small = bool(s.flags & 1) or s.size <= 0.72 * body
    if not small:
        return False
    if line_bbox is None or s.bbox is None:
        return True
    y0, y1 = line_bbox[1], line_bbox[3]
    if y1 <= y0:
        return True
    return (s.bbox[3] - y0) / (y1 - y0) < 0.8


def _looks_like_heading(spans: list[Span], body: float) -> bool:
    return max(sp.size for sp in spans) >= body * 1.15 or all(_is_bold(sp) for sp in spans)


def _body_size(doc: pymupdf.Document) -> float:
    counts: Counter[float] = Counter()
    for pno in range(doc.page_count):
        for b in doc[pno].get_text("dict")["blocks"]:
            if b.get("type") != 0:
                continue
            for line in b["lines"]:
                for s in line["spans"]:
                    counts[round(float(s["size"]), 1)] += len(s["text"])
    return counts.most_common(1)[0][0] if counts else 10.0


def _clean(parts: list[str]) -> str:
    text = "".join(parts)
    text = re.sub(r"(?<=\w)-\n(?=\w)", "", text)  # de-hyphenate line breaks
    text = re.sub(r"[ \t]*\n[ \t]*", " ", text).strip()
    text = re.sub(r"⟧\s*⟦", ",", text)  # "14⟧⟦–⟧⟦17" -> one token
    text = T.MARKER_RE.sub(
        lambda m: "⟦" + m.group(1).replace(",–,", "–").replace(",-,", "-") + "⟧", text
    )
    return text


def _image_rects(doc: pymupdf.Document, min_side: int = 150) -> dict[int, list[pymupdf.Rect]]:
    rects: dict[int, list[pymupdf.Rect]] = {}
    for pno in range(doc.page_count):
        page = doc[pno]
        for info in page.get_images(full=True):
            if min(info[2], info[3]) < min_side:
                continue
            for r in page.get_image_rects(info[0]):
                rects.setdefault(pno + 1, []).append(r)
    return rects


def _inside_image(bbox: tuple, rects: list[pymupdf.Rect]) -> bool:
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    return any(r.x0 - 2 <= cx <= r.x1 + 2 and r.y0 - 2 <= cy <= r.y1 + 2 for r in rects)


def _units(doc: pymupdf.Document, body: float) -> list[Unit]:
    """Text blocks in content order; a heading line inside a block becomes its own unit.
    Text lying inside an embedded image (axis labels, legends) is figure text, not prose."""
    units: list[Unit] = []
    image_rects = _image_rects(doc)
    for pno in range(doc.page_count):
        for b in doc[pno].get_text("dict")["blocks"]:
            if b.get("type") != 0:
                continue
            bbox = tuple(b["bbox"])
            if _inside_image(bbox, image_rects.get(pno + 1, [])):
                continue
            parts: list[str] = []
            spans: list[Span] = []

            def flush(page: int = pno + 1, box: tuple = bbox) -> None:
                nonlocal parts, spans
                text = _clean(parts)
                if text:
                    units.append(Unit(page, box, text, spans, False))
                parts, spans = [], []

            for line in b["lines"]:
                line_spans = [
                    Span(s["text"], float(s["size"]), int(s["flags"]), s["font"], tuple(s["bbox"]))
                    for s in line["spans"]
                    if s["text"]
                ]
                line_bbox = tuple(line["bbox"])
                if not line_spans:
                    continue
                line_text = "".join(sp.text for sp in line_spans).strip()
                if T.heading_name(line_text) and _looks_like_heading(line_spans, body):
                    flush()
                    units.append(Unit(pno + 1, bbox, line_text, line_spans, True))
                    continue
                for sp in line_spans:
                    if _is_superscript(sp, body, line_bbox) and re.fullmatch(
                        r"[\d,\s–-]*\d[\d,\s–-]*", sp.text
                    ):
                        parts.append(f"⟦{sp.text.strip()}⟧")
                    else:
                        parts.append(sp.text)
                    spans.append(sp)
                parts.append("\n")
            flush()
    return _drop_running_text(units)


def _drop_running_text(units: list[Unit]) -> list[Unit]:
    """Running headers and footers repeat on many pages (journal name, DOI, 'Article')."""
    key_pages: dict[str, set[int]] = {}
    for u in units:
        if len(u.text) <= 120 and not u.is_heading:
            key_pages.setdefault(re.sub(r"\d+", "#", u.text), set()).add(u.page)
    running = {k for k, pages in key_pages.items() if len(pages) >= 3}
    return [
        u
        for u in units
        if u.is_heading or len(u.text) > 120 or re.sub(r"\d+", "#", u.text) not in running
    ]


# -- sections ---------------------------------------------------------------------------


def parse_sections(units: list[Unit]) -> list[Section]:
    sections: list[Section] = []
    current = Section(id="front_matter", title="Front matter", text="", page_spans=[])
    buf: list[str] = []
    start = units[0].page if units else 1

    def flush(end_page: int) -> None:
        nonlocal current, buf
        current.text = "\n".join(buf).strip()
        current.page_spans = [(start, end_page)]
        if current.text or current.id != "front_matter":
            sections.append(current)
        buf = []

    for u in units:
        if u.is_heading:
            flush(u.page)
            current = Section(id=T.section_id(u.text), title=u.text, text="", page_spans=[])
            start = u.page
            continue
        if T.CAPTION_RE.match(u.text):
            continue
        buf.append(u.text)
    flush(units[-1].page if units else start)
    return sections


# -- captions ---------------------------------------------------------------------------


def parse_captions(units: list[Unit]) -> tuple[list[Caption], dict[str, tuple[int, tuple]]]:
    captions: list[Caption] = []
    where: dict[str, tuple[int, tuple]] = {}
    for u in units:
        m = T.CAPTION_RE.match(u.text)
        if not m or len(u.text) < 40 or u.is_heading:
            continue
        fig_id = T.fig_id_from_label(m.group(1))
        if fig_id in where:
            continue
        text = T.strip_markers(u.text)
        where[fig_id] = (u.page, u.bbox)
        captions.append(
            Caption(
                fig_id=fig_id, text=text, panel_labels=T.panel_labels(text[m.end() :]), page=u.page
            )
        )
    return captions, where


# -- images -----------------------------------------------------------------------------


def _link_caption(page: int, rect, captions: list[Caption], where) -> str | None:
    """Figure caption on the same page nearest below the image, else the first figure caption
    on a later page. Refined geometrically at M3."""
    same = [c for c in captions if c.page == page and c.fig_id.startswith("Fig")]
    if same:
        return min(same, key=lambda c: abs(where[c.fig_id][1][1] - rect.y1)).fig_id
    later = [c for c in captions if (c.page or 0) > page and c.fig_id.startswith("Fig")]
    return min(later, key=lambda c: c.page or 0).fig_id if later else None


def extract_images(
    doc: pymupdf.Document,
    out_dir: Path,
    captions: list[Caption],
    where,
    *,
    min_side: int = 150,
    pdf_path: Path | None = None,
) -> list[EmbeddedImage]:
    out_dir.mkdir(parents=True, exist_ok=True)
    images: list[EmbeddedImage] = []
    seen: set[int] = set()
    for pno in range(doc.page_count):
        page = doc[pno]
        for info in page.get_images(full=True):
            xref, width, height = info[0], info[2], info[3]
            if xref in seen or min(width, height) < min_side:
                continue
            rects = page.get_image_rects(xref)
            if not rects:
                continue
            seen.add(xref)
            img_id = f"p{pno + 1}_x{xref}"
            path: Path | None = out_dir / f"{img_id}.png"
            try:
                pix = pymupdf.Pixmap(doc, xref)
                if pix.colorspace is None or pix.colorspace.n not in (1, 3):
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                if pix.alpha:
                    pix = pymupdf.Pixmap(pix, 0)
                pix.save(path)
                cs = pix.colorspace.name if pix.colorspace else None
            except Exception as exc:  # noqa: BLE001 - odd encodings are recorded, not fatal
                path, cs = None, f"unextractable: {type(exc).__name__}"
            rect = rects[0]
            images.append(
                EmbeddedImage(
                    id=img_id,
                    page=pno + 1,
                    bbox=(rect.x0, rect.y0, rect.x1, rect.y1),
                    path=str(path) if path else "",
                    width=width,
                    height=height,
                    colorspace=cs,
                    fig_id=_link_caption(pno + 1, rect, captions, where),
                    source_file=pdf_path.name if pdf_path else None,
                )
            )
    return images


# -- driver -----------------------------------------------------------------------------


def parse_pdf(pdf_path: Path | str, out_dir: Path | str) -> Document:
    pdf_path, out = Path(pdf_path), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(pdf_path)
    try:
        body = _body_size(doc)
        units = _units(doc, body)
        sections = parse_sections(units)
        captions, where = parse_captions(units)
        images = extract_images(doc, out / "images", captions, where, pdf_path=pdf_path)
        ref_text = next((s.text for s in sections if s.id == "references"), "")
        references = T.split_numbered_references(ref_text)
        citations = T.citation_contexts(sections, len(references))
        if not citations:
            citations = T.author_year_contexts(sections, references)
    finally:
        doc.close()
    return Document(
        source_path=str(pdf_path),
        format="pdf",
        sections=sections,
        captions=captions,
        images=images,
        references=references,
        citations=citations,
    )
