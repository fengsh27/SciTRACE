"""DOCX manuscript parser on python-docx: headings by style, captions by pattern or style,
embedded images from the package in order of appearance, references after the heading,
citations as superscript numbers, [n] brackets or author-year."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from docx import Document as DocxDocument

from scitrace.ingest import text as T
from scitrace.schemas.document import Caption, Document, EmbeddedImage, Reference, Section

BLIP_RE = re.compile(r'r:embed="(rId\d+)"')


def _para_text(para) -> str:
    parts: list[str] = []
    for run in para.runs:
        t = run.text
        if not t:
            continue
        if run.font.superscript and re.fullmatch(r"[\d,\s–-]*\d[\d,\s–-]*", t):
            parts.append(f"⟦{t.strip()}⟧")
        else:
            parts.append(t)
    return T.normalize_markers("".join(parts)).strip()


def _is_heading(para, text: str) -> bool:
    style = (para.style.name or "").lower() if para.style is not None else ""
    if style.startswith("heading") or style == "title":
        return True
    if T.heading_name(text) and para.runs and all(r.bold for r in para.runs if r.text.strip()):
        return True
    return False


def parse_docx(path: Path | str, out_dir: Path | str) -> Document:
    path, out = Path(path), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    d = DocxDocument(str(path))

    sections: list[Section] = []
    captions: list[Caption] = []
    caption_at: list[tuple[int, str]] = []  # paragraph index -> fig_id
    image_order: list[tuple[int, str]] = []  # paragraph index -> rId
    current = Section(id="front_matter", title="Front matter", text="")
    buf: list[str] = []
    ref_paras: list[str] = []
    in_refs = False

    def flush() -> None:
        nonlocal current, buf
        current.text = "\n".join(buf).strip()
        if current.text or current.id != "front_matter":
            sections.append(current)
        buf = []

    for i, para in enumerate(d.paragraphs):
        text = _para_text(para)
        for rid in BLIP_RE.findall(para._p.xml):
            image_order.append((i, rid))
        if not text:
            continue
        if _is_heading(para, text) and len(text) <= 80:
            flush()
            current = Section(id=T.section_id(text), title=text, text="")
            in_refs = current.id == "references"
            continue
        style = (para.style.name or "").lower() if para.style is not None else ""
        m = T.CAPTION_RE.match(text)
        if (m and len(text) >= 40) or style == "caption":
            fig_id = T.fig_id_from_label(m.group(1)) if m else f"Fig{len(captions) + 1}"
            if fig_id not in {c.fig_id for c in captions}:
                clean = T.strip_markers(text)
                captions.append(
                    Caption(
                        fig_id=fig_id,
                        text=clean,
                        panel_labels=T.panel_labels(clean[m.end() :] if m else clean),
                        page=None,
                    )
                )
                caption_at.append((i, fig_id))
            continue
        if in_refs:
            ref_paras.append(T.strip_markers(text))
        buf.append(text)
    flush()

    references = _references(ref_paras)
    for s in sections:
        if s.id == "references":
            s.text = "\n".join(ref_paras)
    images = _images(d, path, out / "images", image_order, caption_at)
    citations = T.citation_contexts(sections, len(references))
    if not citations:
        citations = T.author_year_contexts(sections, references)
    return Document(
        source_path=str(path),
        format="docx",
        sections=sections,
        captions=captions,
        images=images,
        references=references,
        citations=citations,
    )


def _references(paras: list[str]) -> list[Reference]:
    if not paras:
        return []
    if len(paras) == 1:
        return T.split_numbered_references(paras[0])
    refs: list[Reference] = []
    for i, p in enumerate(paras, start=1):
        m = re.match(r"^\s*(?:\[(\d{1,3})\]|(\d{1,3})[.)])\s*", p)
        idx = int(m.group(1) or m.group(2)) if m else i
        body = p[m.end() :] if m else p
        refs.append(
            Reference(
                index=idx,
                raw=body,
                parsed=T.parse_reference_string(body),
                doi=T.first(T.DOI_RE, body),
                pmid=T.first(T.PMID_RE, body),
            )
        )
    return refs


def _images(d, path: Path, out_dir: Path, image_order, caption_at) -> list[EmbeddedImage]:
    images: list[EmbeddedImage] = []
    rels = d.part.rels
    if not image_order:
        return images
    out_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        for n, (pidx, rid) in enumerate(image_order, start=1):
            rel = rels.get(rid)
            if rel is None or "image" not in rel.reltype:
                continue
            target = rel.target_ref
            member = "word/" + target.lstrip("/") if not target.startswith("word/") else target
            if member not in names:
                member = next((m for m in names if m.endswith(Path(target).name)), None)
            if member is None:
                continue
            ext = Path(member).suffix.lower() or ".bin"
            dest = out_dir / f"img{n:03d}{ext}"
            dest.write_bytes(z.read(member))
            width = height = 0
            cs = None
            try:
                import pymupdf

                pix = pymupdf.Pixmap(str(dest))
                width, height, cs = (
                    pix.width,
                    pix.height,
                    pix.colorspace.name if pix.colorspace else None,
                )
            except Exception:  # noqa: BLE001 - emf/wmf and friends
                cs = f"unreadable: {ext}"
            following = [fid for (ci, fid) in caption_at if ci >= pidx]
            fig_id = following[0] if following else None
            images.append(
                EmbeddedImage(
                    id=f"img{n:03d}",
                    page=0,
                    bbox=(0, 0, 0, 0),
                    path=str(dest),
                    width=width,
                    height=height,
                    colorspace=cs,
                    fig_id=fig_id,
                )
            )
    return images
