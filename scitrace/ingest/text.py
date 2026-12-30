"""Text utilities shared by the manuscript parsers (PDF, JATS XML, DOCX)."""

from __future__ import annotations

import re

from scitrace.schemas.document import CitationContext, ParsedRef, Reference, Section

MAJOR_HEADINGS = {
    "abstract",
    "summary",
    "introduction",
    "background",
    "results",
    "results and discussion",
    "discussion",
    "conclusion",
    "conclusions",
    "methods",
    "materials and methods",
    "experimental procedures",
    "online methods",
    "star methods",
    "data availability",
    "code availability",
    "references",
    "acknowledgements",
    "acknowledgments",
    "author contributions",
    "competing interests",
    "additional information",
    "supplementary information",
    "funding",
    "ethics declarations",
    "reporting summary",
}
CAPTION_RE = re.compile(
    r"^\s*((?:Supplementary|Extended Data|Source Data)?\s*(?:Fig\.|Figure|Table)\s*S?\d+[a-z]?)"
    r"\s*[|.:]?\s*",
    re.I,
)
PANEL_RE = re.compile(r"(?:(?<=^)|(?<=[.;:] )|(?<=\())([a-z])(?:[,–-] ?([a-z]))*(?=[ ,.)])")
PANEL_UPPER_RE = re.compile(r"(?:(?<=^)|(?<=[.;:] )|(?<=\())([A-Z])(?:[,–-] ?([A-Z]))*(?=[ ,.)])")
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s,;]+")
YEAR_RE = re.compile(r"\((\d{4})\)")
PMID_RE = re.compile(r"PMID[:\s]*(\d{6,9})")
AUTHOR_YEAR_RE = re.compile(
    r"\(((?:[A-Z][A-Za-z'’\-]+(?: et al\.| and [A-Z][A-Za-z'’\-]+| & [A-Z][A-Za-z'’\-]+)?,? "
    r"\d{4}[a-z]?(?:; ?)?)+)\)"
)
# isotope notation such as [13]C or [3H] is not a citation: no letter may follow the bracket
BRACKET_RE = re.compile(r"\[(\d{1,3}(?:\s*[,–-]\s*\d{1,3})*)\](?![A-Za-z])")
MARKER_RE = re.compile(r"⟦([^⟧]*)⟧")
# a superscript number glued to a letter is an isotope (¹³C, ³H), not a citation
CITING_MARKER_RE = re.compile(r"⟦([^⟧]*)⟧(?![A-Za-z])")
SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\[⟦])")
NON_CITING_SECTIONS = {
    "front_matter",
    "references",
    "acknowledgements",
    "acknowledgments",
    "author_contributions",
    "competing_interests",
    "additional_information",
    "ethics_declarations",
}


def heading_name(text: str) -> str | None:
    t = text.strip().rstrip(".:").lower()
    t = re.sub(r"^\d+(\.\d+)*\.?\s*", "", t)  # "2. Methods"
    return t if t in MAJOR_HEADINGS else None


def section_id(title: str) -> str:
    name = heading_name(title) or title.strip().lower()
    return re.sub(r"\W+", "_", name).strip("_") or "section"


def fig_id_from_label(label: str) -> str:
    label = re.sub(r"\s+", " ", label.strip())
    m = re.match(
        r"(Supplementary|Extended Data|Source Data)?\s*(Fig\.|Figure|Table)\s*(S?\d+[a-z]?)",
        label,
        re.I,
    )
    if not m:
        return label
    prefix = {"supplementary": "S", "extended data": "ED", "source data": "SD"}.get(
        (m.group(1) or "").lower(), ""
    )
    kind = "Table" if m.group(2).lower().startswith("table") else "Fig"
    num = m.group(3)
    if prefix == "S" and num.upper().startswith("S"):
        prefix = ""
    return f"{kind}{prefix}{num}"


def panel_labels(caption_body: str) -> list[str]:
    """Panel letters named in a caption, as a contiguous run from 'a' (or 'A'). Whichever case
    yields the longer run wins; letters are returned as written in the caption."""
    best: list[str] = []
    for rx, start in ((PANEL_RE, "a"), (PANEL_UPPER_RE, "A")):
        labels: list[str] = []
        for pm in rx.finditer(caption_body):
            a, b = pm.group(1), pm.group(2)
            if b and ord(b) > ord(a) and ord(b) - ord(a) < 12:
                labels.extend(chr(c) for c in range(ord(a), ord(b) + 1))
            else:
                labels.append(a)
        run: list[str] = []
        for i, ch in enumerate(sorted(set(labels))):
            if ch == chr(ord(start) + i):
                run.append(ch)
            else:
                break
        if len(run) > len(best):
            best = run
    return best


def expand_numbers(nums: str) -> list[int]:
    out: list[int] = []
    for part in re.split(r"[,\s]+", nums.strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*[–-]\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if 0 < b - a < 60:
                out.extend(range(a, b + 1))
        elif part.isdigit():
            out.append(int(part))
    return out


def first(rx: re.Pattern, text: str) -> str | None:
    m = rx.search(text)
    if not m:
        return None
    return m.group(1) if m.groups() else m.group(0).rstrip(".")


def parse_reference_string(raw: str) -> ParsedRef | None:
    """Heuristic parse of 'Author, A. B., Other, C. & Last, D. Title. Journal vol, pages (year).'"""
    year = first(YEAR_RE, raw)
    doi = first(DOI_RE, raw)
    m = re.match(
        r"^(?P<authors>.+?(?: et al\.|(?: &| and) [A-Z][^.]*?\.(?:[ -]?[A-Z]\.)*))"
        r"\s+(?P<rest>[A-Za-z0-9\u00C0-\u024F].*)$",  # titles may start in lower case (limma)
        raw,
    ) or re.match(  # a single author: 'Ong, S. E. The expanding field of SILAC. ...'
        r"^(?P<authors>[A-Z\u00C0-\u024F][^,.]{1,40}, (?:[A-Z]\.[ -]?)+)"
        r"\s*(?P<rest>[A-Za-z0-9\u00C0-\u024F].*)$",
        raw,
    )
    authors: list[str] = []
    rest = raw
    if m:
        authors = [
            a.strip()
            for a in re.split(r",(?= [A-Z][a-z])| & | and ", m.group("authors"))
            if a.strip()
        ]
        rest = m.group("rest")
    title = journal = volume = pages = None
    tm = re.match(
        r"^(?P<title>[^.]+(?:\.[^.]+)*?)\.\s+(?P<journal>[A-Z][^0-9]+?)\s+(?P<vol>\d+[A-Za-z]?),\s*"
        r"(?P<pages>[\w–\-]+)",
        rest,
    )
    if tm:
        title = tm.group("title")
        journal = tm.group("journal").strip().rstrip(",")
        volume, pages = tm.group("vol"), tm.group("pages")
    else:
        tm = re.match(r"^(?P<title>[^.]+)\.\s+(?P<journal>.+?)(?:\s+\(\d{4}\)|$)", rest)
        if tm:
            title, journal = tm.group("title"), tm.group("journal").strip()
    if not (authors or title or year):
        return None
    return ParsedRef(
        authors=authors,
        year=int(year) if year else None,
        title=title,
        journal=journal,
        volume=volume,
        pages=pages,
        doi=doi.rstrip(".") if doi else None,
    )


def split_numbered_references(text: str) -> list[Reference]:
    """Split a flat numbered reference list; numbers must increase by one to count.

    A number inside an entry ('Bowtie 2. Nat Methods') is preceded by a bare word; a real entry
    start follows the end of the previous entry: a period, bracket, or a URL/DOI token. Such a
    'strong' start is preferred whenever one exists for the expected number.
    """
    if not text:
        return []
    flat = re.sub(r"\s+", " ", text)
    matches = list(
        re.finditer(r"(?:(?<=^)|(?<=[\s.)\]]))(\d{1,3})\.\s+(?=[A-Za-z\u00C0-\u024F\"'(])", flat)
    )

    def strong(m: re.Match) -> bool:
        before = flat[: m.start()].rstrip()
        if not before:
            return True
        if before[-1] in ".)]":
            return True
        last_token = before.split(" ")[-1]
        return "/" in last_token or last_token.lower().startswith("doi")

    positions: list[tuple[int, int]] = []
    expected = 1
    k = 0
    while k < len(matches):
        wanted = [n for n in (expected, expected + 1 if positions else -1) if n > 0]
        chosen = None
        for n in wanted:
            cands = [m for m in matches[k:] if int(m.group(1)) == n]
            if not cands:
                continue
            strong_c = [m for m in cands if strong(m)]
            chosen = strong_c[0] if strong_c else cands[0]
            break
        if chosen is None:
            break
        positions.append((int(chosen.group(1)), chosen.start()))
        expected = int(chosen.group(1)) + 1
        k = next(i for i, m in enumerate(matches) if m.start() == chosen.start()) + 1
    refs: list[Reference] = []
    for i, (n, start) in enumerate(positions):
        end = positions[i + 1][1] if i + 1 < len(positions) else len(flat)
        body = re.sub(r"^\d{1,3}\.\s+", "", flat[start:end].strip())
        refs.append(
            Reference(
                index=n,
                raw=body,
                parsed=parse_reference_string(body),
                doi=first(DOI_RE, body),
                pmid=first(PMID_RE, body),
            )
        )
    return refs


def citation_contexts(sections: list[Section], n_refs: int) -> list[CitationContext]:
    """Sentences containing ⟦n⟧ markers (superscripts, xrefs) or [n] brackets."""
    contexts: list[CitationContext] = []
    k = 0
    for sec in sections:
        if sec.id in NON_CITING_SECTIONS:
            continue
        for sentence in SENTENCE_END_RE.split(sec.text):
            refs: list[int] = []
            for m in CITING_MARKER_RE.finditer(sentence):
                refs.extend(expand_numbers(m.group(1).replace("–", "-")))
            for m in BRACKET_RE.finditer(sentence):
                refs.extend(expand_numbers(m.group(1)))
            refs = [r for r in refs if 1 <= r <= max(n_refs, 1)]
            if not refs:
                continue
            k += 1
            clean = MARKER_RE.sub(r"[\1]", sentence).strip()
            contexts.append(
                CitationContext(
                    id=f"cit{k:04d}",
                    ref_indices=sorted(set(refs)),
                    sentence=clean,
                    section_id=sec.id,
                    page=sec.page_spans[0][0] if sec.page_spans else None,
                )
            )
    return contexts


def author_year_contexts(
    sections: list[Section], references: list[Reference]
) -> list[CitationContext]:
    """Author-year styles: '(Smith et al., 2019)' matched to a reference by surname and year."""
    index: dict[tuple[str, int], int] = {}
    for r in references:
        if r.parsed and r.parsed.authors and r.parsed.year:
            surname = re.split(r"[, ]", r.parsed.authors[0])[0].lower()
            index.setdefault((surname, r.parsed.year), r.index)
    contexts: list[CitationContext] = []
    if not index:
        return contexts
    k = 0
    for sec in sections:
        if sec.id in NON_CITING_SECTIONS:
            continue
        for sentence in SENTENCE_END_RE.split(sec.text):
            hits: list[int] = []
            for m in AUTHOR_YEAR_RE.finditer(sentence):
                for item in m.group(1).split(";"):
                    mm = re.match(r"\s*([A-Z][A-Za-z'’\-]+).*?(\d{4})", item)
                    if mm and (mm.group(1).lower(), int(mm.group(2))) in index:
                        hits.append(index[(mm.group(1).lower(), int(mm.group(2)))])
            if hits:
                k += 1
                contexts.append(
                    CitationContext(
                        id=f"cit{k:04d}",
                        ref_indices=sorted(set(hits)),
                        sentence=sentence.strip(),
                        section_id=sec.id,
                        page=sec.page_spans[0][0] if sec.page_spans else None,
                    )
                )
    return contexts


def strip_markers(text: str) -> str:
    return MARKER_RE.sub(r"\1", text)


def normalize_markers(text: str) -> str:
    """Join adjacent markers: '⟦14⟧–⟦17⟧' -> '⟦14–17⟧', '⟦1⟧,⟦3⟧' -> '⟦1,3⟧'."""
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r"⟧\s*([,–-]?)\s*⟦", lambda m: m.group(1) or ",", text)
    return text
