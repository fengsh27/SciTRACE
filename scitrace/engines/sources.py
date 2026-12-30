"""Source text for cited works: Europe PMC full text (JATS XML), an open-access PDF, or the
abstract the identity stage already collected. Deterministic; cached through Http."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from scitrace.engines.scholarly import Http, RouteError, normalize_pmcid

EPMC_FULLTEXT = "https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML"
UNPAYWALL = "https://api.unpaywall.org/v2/{doi}"
STOP = set(
    """the of and in to a is for with that on by as are was were be this from at or an which
    we it its these those their has have had not but also than into between during after
    before both each other such can may using used use based study studies results result
    show shown showed found data our here however therefore thus whereas while within""".split()
)


@dataclass
class Passage:
    id: str
    section: str
    text: str


@dataclass
class SourceText:
    kind: str  # full_text | abstract | none
    origin: str = ""  # europepmc:PMC..., pdf:<url>, abstract:<route>, none
    abstract: str | None = None
    passages: list[Passage] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        parts = [self.abstract or ""] + [p.text for p in self.passages]
        return "\n".join(x for x in parts if x)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "origin": self.origin,
            "abstract": self.abstract,
            "n_passages": len(self.passages),
            "chars": len(self.text),
            "notes": self.notes,
        }


# -- JATS full text -----------------------------------------------------------------------


def _itertext(el: ET.Element) -> str:
    parts: list[str] = []
    if el.text:
        parts.append(el.text)
    for child in el:
        tag = child.tag.split("}")[-1]
        if tag in ("xref", "table-wrap", "fig", "disp-formula", "supplementary-material"):
            pass  # citation markers and floats: not prose
        else:
            parts.append(_itertext(child))
        if child.tail:
            parts.append(child.tail)
    return "".join(parts)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def passages_from_jats(xml_text: str) -> tuple[str | None, list[Passage]]:
    root = ET.fromstring(xml_text)
    abstract = None
    for ab in root.iter():
        if ab.tag.split("}")[-1] == "abstract":
            abstract = _norm(_itertext(ab))
            break
    passages: list[Passage] = []
    body = next((el for el in root.iter() if el.tag.split("}")[-1] == "body"), None)
    if body is None:
        return abstract, passages
    k = 0

    def walk(sec: ET.Element, title: str) -> None:
        nonlocal k
        for child in sec:
            tag = child.tag.split("}")[-1]
            if tag == "title":
                continue
            if tag == "sec":
                t = child.find("title")
                sub = _norm(_itertext(t)) if t is not None else title
                walk(child, f"{title} / {sub}" if title and sub and sub != title else sub or title)
            elif tag == "p":
                text = _norm(_itertext(child))
                if len(text) >= 40:
                    k += 1
                    passages.append(Passage(f"P{k}", title or "Body", text))

    walk(body, "")
    return abstract, passages


def passages_from_text(text: str, section: str = "Text") -> list[Passage]:
    paras = [p for p in re.split(r"\n\s*\n|\n(?=[A-Z])", text) if len(_norm(p)) >= 40]
    return [Passage(f"P{i + 1}", section, _norm(p)) for i, p in enumerate(paras)]


def pdf_to_text(data: bytes) -> str:
    import pymupdf

    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return "\n\n".join(page.get_text() for page in doc)


# -- retrieval ----------------------------------------------------------------------------


def fetch_source(
    work: dict[str, Any], http: Http, *, full_text: bool = True, unpaywall_email: str | None = None
) -> SourceText:
    """Best available text for a resolved work. Never raises: failures become notes."""
    abstract = work.get("abstract") or None
    pmcid = normalize_pmcid(work.get("pmcid"))
    notes: list[str] = []
    if full_text and pmcid:
        try:
            status, xml_text = http.get_text(EPMC_FULLTEXT.format(pmcid=pmcid))
            if status == 200 and xml_text and "<body" in xml_text:
                ab, passages = passages_from_jats(xml_text)
                if passages:
                    return SourceText(
                        "full_text", f"europepmc:{pmcid}", ab or abstract, passages, notes
                    )
                notes.append(f"{pmcid}: full text XML has no body paragraphs")
            else:
                notes.append(f"{pmcid}: no full text XML at Europe PMC (HTTP {status})")
        except (RouteError, ET.ParseError) as exc:
            notes.append(f"{pmcid}: {exc}")
    if full_text:
        urls = [
            u for u in (work.get("oa_url"),) if u and u.lower().endswith((".pdf", "/pdf", "/pdf/"))
        ]
        if unpaywall_email and work.get("doi") and not urls:
            try:
                _, body = http.get_json(
                    UNPAYWALL.format(doi=work["doi"]),
                    {"email": unpaywall_email},
                    secret={"email"},
                )
                loc = (body or {}).get("best_oa_location") or {}
                if loc.get("url_for_pdf"):
                    urls.append(loc["url_for_pdf"])
            except RouteError as exc:
                notes.append(f"unpaywall: {exc}")
        for url in urls[:1]:
            try:
                status, data = http.get_bytes(url)
                if status == 200 and data and data[:5] == b"%PDF-":
                    text = pdf_to_text(data)
                    passages = passages_from_text(text)
                    if passages:
                        return SourceText("full_text", f"pdf:{url}", abstract, passages, notes)
                notes.append(f"{url}: not a PDF (HTTP {status})")
            except Exception as exc:  # noqa: BLE001 - publisher hosts fail in many ways
                notes.append(f"{url}: {type(exc).__name__}: {str(exc)[:120]}")
    if abstract:
        return SourceText("abstract", "abstract:index", abstract, [], notes)
    return SourceText("none", "none", None, [], notes)


# -- passage selection --------------------------------------------------------------------


def _words(text: str) -> list[str]:
    return [
        w for w in re.findall(r"[a-z0-9][a-z0-9\-]+", text.lower()) if w not in STOP and len(w) > 2
    ]


def select_passages(
    source: SourceText, query: str, max_passages: int, max_chars: int
) -> list[Passage]:
    """Paragraphs most related to the claim, in document order. Rare words weigh more."""
    if not source.passages:
        return []
    if len(source.passages) <= max_passages:
        chosen = source.passages
    else:
        df: Counter[str] = Counter()
        tokenized = []
        for p in source.passages:
            ws = set(_words(p.text))
            tokenized.append(ws)
            df.update(ws)
        n = len(source.passages)
        q = set(_words(query))
        scored = []
        for i, ws in enumerate(tokenized):
            score = sum(math.log((n + 1) / (df[w] + 0.5)) for w in q & ws)
            scored.append((score, i))
        scored.sort(key=lambda x: (-x[0], x[1]))
        keep = sorted(i for _, i in scored[:max_passages])
        chosen = [source.passages[i] for i in keep]
    return [Passage(p.id, p.section, p.text[:max_chars]) for p in chosen]


# -- quote verification -------------------------------------------------------------------

_QUOTE_NORM = str.maketrans(
    {
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u00a0": " ",
    }
)


def normalize_quote(text: str) -> str:
    text = text.translate(_QUOTE_NORM).lower()
    text = re.sub(r"[^a-z0-9%.,;:()/+\- ]+", " ", text)  # quotes and symbols are not compared
    return re.sub(r"\s+", " ", text).strip(" .")


def verify_quote(quote: str | None, source_text: str) -> bool:
    """Exact match after whitespace, case and typographic normalization. Ellipses split the
    quote into pieces that must each occur, in order."""
    if not quote or not quote.strip():
        return False
    haystack = normalize_quote(source_text)
    pos = 0
    for piece in re.split(r"\s*(?:\.\.\.|\u2026|\[\.\.\.\])\s*", quote):
        needle = normalize_quote(piece)
        if not needle:
            continue
        if len(needle) < 12:
            return False
        idx = haystack.find(needle, pos)
        if idx < 0:
            return False
        pos = idx + len(needle)
    return True
