"""JATS / NLM XML manuscript parser (what PubMed Central and Europe PMC serve).

Structured input, so sections, captions, references and citation cross-references are read
directly instead of inferred. Figure binaries are not in the XML; graphics are matched by file
stem against ``media_dirs`` (for example the figure JPGs in a Europe PMC supplementary archive).
"""

from __future__ import annotations

import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

from scitrace.ingest import text as T
from scitrace.schemas.document import (
    Caption,
    Document,
    EmbeddedImage,
    ParsedRef,
    Reference,
    Section,
)

XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
SKIP_INLINE = {"fig", "table-wrap", "supplementary-material", "fig-group", "disp-formula"}


def _tag(el: ET.Element) -> str:
    return el.tag.split("}")[-1]


def _text(el: ET.Element | None, ref_map: dict[str, int] | None = None) -> str:
    if el is None:
        return ""
    parts: list[str] = [el.text or ""]
    for child in el:
        tag = _tag(child)
        if tag == "xref" and ref_map is not None and child.get("ref-type") == "bibr":
            nums = [ref_map[r] for r in (child.get("rid") or "").split() if r in ref_map]
            parts.append("⟦" + ",".join(str(n) for n in nums) + "⟧" if nums else (child.text or ""))
        elif tag in SKIP_INLINE:
            pass
        else:
            parts.append(_text(child, ref_map))
        parts.append(child.tail or "")
    return "".join(parts)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", T.normalize_markers(text)).strip()


# -- references -------------------------------------------------------------------------


def _ref_map(root: ET.Element) -> tuple[dict[str, int], list[ET.Element]]:
    refs = list(root.iter("ref"))
    ref_map: dict[str, int] = {}
    for i, ref in enumerate(refs, start=1):
        label = ref.find("label")
        num = None
        if label is not None and label.text:
            m = re.search(r"\d+", label.text)
            num = int(m.group(0)) if m else None
        ref_map[ref.get("id", f"ref{i}")] = num or i
    return ref_map, refs


def _parse_ref(ref: ET.Element, index: int) -> Reference:
    cit = next(
        (c for c in ref if _tag(c) in ("element-citation", "mixed-citation", "citation")), None
    )
    raw = _norm(_text(cit if cit is not None else ref))
    raw = re.sub(r"^\d{1,3}\.\s*", "", raw)
    raw = re.sub(
        r"(?<=[A-Za-z.])(?=\d+,\s*\S)", " ", raw
    )  # 'Health Care16, 1120' -> 'Care 16, 1120'
    parsed = None
    doi = pmid = None
    if cit is not None:
        authors: list[str] = []
        for name in cit.iter("name"):
            sur = _text(name.find("surname")).strip()
            given = _text(name.find("given-names")).strip()
            authors.append(f"{sur}, {given}".strip(", "))
        for collab in cit.iter("collab"):
            authors.append(_text(collab).strip())
        for pid in cit.iter("pub-id"):
            kind = (pid.get("pub-id-type") or "").lower()
            if kind == "doi":
                doi = (pid.text or "").strip() or None
            elif kind == "pmid":
                pmid = (pid.text or "").strip() or None
        year_el = cit.find(".//year")
        year = None
        if year_el is not None and year_el.text:
            m = re.search(r"\d{4}", year_el.text)
            year = int(m.group(0)) if m else None
        title = (
            _norm(_text(cit.find(".//article-title")))
            or _norm(_text(cit.find(".//chapter-title")))
            or None
        )
        source = _norm(_text(cit.find(".//source"))) or None
        volume = _norm(_text(cit.find(".//volume"))) or None
        fpage, lpage = _norm(_text(cit.find(".//fpage"))), _norm(_text(cit.find(".//lpage")))
        pages = f"{fpage}–{lpage}" if fpage and lpage else (fpage or None)
        if authors or title or year or source:
            parsed = ParsedRef(
                authors=authors,
                year=year,
                title=title,
                journal=source,
                volume=volume,
                pages=pages,
                doi=doi,
                pmid=pmid,
            )
    if parsed is None:
        parsed = T.parse_reference_string(raw)
    doi = doi or T.first(T.DOI_RE, raw)
    return Reference(index=index, raw=raw, parsed=parsed, doi=doi, pmid=pmid)


# -- sections ---------------------------------------------------------------------------


def _section_from(sec: ET.Element, ref_map: dict[str, int], fallback_title: str) -> Section:
    title_el = sec.find("title")
    title = _norm(_text(title_el)) if title_el is not None else fallback_title
    parts: list[str] = []
    for child in sec:
        tag = _tag(child)
        if tag == "title":
            continue
        if tag == "sec":
            sub = _section_from(child, ref_map, "")
            parts.append((sub.title + ". " if sub.title else "") + sub.text)
        elif tag in SKIP_INLINE:
            continue
        else:
            parts.append(_norm(_text(child, ref_map)))
    sid = T.section_id(title) if title else "section"
    stype = (sec.get("sec-type") or "").lower()
    if stype and T.heading_name(stype.replace("-", " ")):
        sid = T.section_id(stype.replace("-", " "))
    return Section(
        id=sid, title=title or fallback_title, text="\n".join(p for p in parts if p).strip()
    )


def parse_sections(root: ET.Element, ref_map: dict[str, int]) -> list[Section]:
    sections: list[Section] = []
    front = root.find("front")
    if front is not None:
        meta = front.find("article-meta")
        title = _norm(_text(meta.find(".//article-title"))) if meta is not None else ""
        abstract = meta.find("abstract") if meta is not None else None
        if title:
            sections.append(Section(id="front_matter", title="Front matter", text=title))
        if abstract is not None:
            sections.append(
                Section(id="abstract", title="Abstract", text=_norm(_text(abstract, ref_map)))
            )
    body = root.find("body")
    if body is not None:
        loose: list[str] = []
        for child in body:
            if _tag(child) == "sec":
                sections.append(_section_from(child, ref_map, "Body"))
            elif _tag(child) not in SKIP_INLINE:
                loose.append(_norm(_text(child, ref_map)))
        if loose:
            sections.insert(len(sections), Section(id="body", title="Body", text="\n".join(loose)))
    back = root.find("back")
    if back is not None:
        for child in back:
            tag = _tag(child)
            if tag == "sec":
                sections.append(_section_from(child, ref_map, "Back matter"))
            elif tag == "ack":
                sections.append(
                    Section(
                        id="acknowledgements", title="Acknowledgements", text=_norm(_text(child))
                    )
                )
            elif tag == "ref-list":
                sections.append(Section(id="references", title="References", text=""))
    # de-duplicate ids
    seen: dict[str, int] = {}
    for s in sections:
        n = seen.get(s.id, 0)
        seen[s.id] = n + 1
        if n:
            s.id = f"{s.id}_{n + 1}"
    return sections


# -- figures ----------------------------------------------------------------------------


def _find_media(stem: str, media_dirs: list[Path]) -> Path | None:
    stem_l = stem.lower()
    for d in media_dirs:
        if not d.exists():
            continue
        for p in d.iterdir():
            if p.is_file() and p.stem.lower() == stem_l:
                return p
    return None


def parse_figures(
    root: ET.Element, out_dir: Path, media_dirs: list[Path], xml_path: Path | None = None
) -> tuple[list[Caption], list[EmbeddedImage]]:
    captions: list[Caption] = []
    images: list[EmbeddedImage] = []
    seen: set[str] = set()
    for wrap in list(root.iter("fig")) + list(root.iter("table-wrap")):
        label = _norm(_text(wrap.find("label")))
        if not label:
            label = "Table 0" if _tag(wrap) == "table-wrap" else "Fig. 0"
        fig_id = T.fig_id_from_label(label)
        if fig_id in seen:
            continue
        seen.add(fig_id)
        cap = wrap.find("caption")
        cap_text = " ".join(_norm(_text(c)) for c in cap) if cap is not None else ""
        full = f"{label} | {cap_text}".strip(" |")
        captions.append(
            Caption(fig_id=fig_id, text=full, panel_labels=T.panel_labels(cap_text), page=None)
        )
        for gi, graphic in enumerate(wrap.iter("graphic")):
            href = graphic.get(XLINK_HREF) or graphic.get("href") or ""
            stem = Path(href).stem
            src = _find_media(stem, media_dirs) if stem else None
            img_id = f"{fig_id}_g{gi + 1}"
            width = height = 0
            path = ""
            cs = None
            if src is not None:
                out_dir.mkdir(parents=True, exist_ok=True)
                dest = out_dir / f"{img_id}{src.suffix.lower()}"
                dest.unlink(missing_ok=True)  # a previous copy may be read-only
                shutil.copyfile(src, dest)
                path = str(dest)
                try:
                    import pymupdf

                    pix = pymupdf.Pixmap(str(dest))
                    width, height = pix.width, pix.height
                    cs = pix.colorspace.name if pix.colorspace else None
                except Exception:  # noqa: BLE001
                    pass
            images.append(
                EmbeddedImage(
                    id=img_id,
                    source_file=xml_path.name if xml_path else None,
                    page=0,
                    bbox=(0, 0, 0, 0),
                    path=path,
                    width=width,
                    height=height,
                    colorspace=cs or (None if path else f"missing: {href}"),
                    fig_id=fig_id,
                )
            )
    return captions, images


# -- driver -----------------------------------------------------------------------------


def parse_jats(
    xml_path: Path | str, out_dir: Path | str, media_dirs: list[Path] | None = None
) -> Document:
    xml_path, out = Path(xml_path), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    root = ET.parse(xml_path).getroot()
    if _tag(root) != "article":
        art = next(root.iter("article"), None)
        if art is None:
            raise ValueError(f"{xml_path}: no <article> element; not JATS")
        root = art
    ref_map, refs = _ref_map(root)
    references = [
        _parse_ref(r, ref_map[r.get("id", f"ref{i}")]) for i, r in enumerate(refs, start=1)
    ]
    references.sort(key=lambda r: r.index)
    sections = parse_sections(root, ref_map)
    captions, images = parse_figures(root, out / "images", media_dirs or [], xml_path)
    citations = T.citation_contexts(sections, len(references))
    if not citations:
        citations = T.author_year_contexts(sections, references)
    return Document(
        source_path=str(xml_path),
        format="jats",
        sections=sections,
        captions=captions,
        images=images,
        references=references,
        citations=citations,
    )
