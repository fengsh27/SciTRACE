"""Reference lists for the synthetic benchmark: real works from a fixed registry, formatted in a
Nature-like numbered style, plus the mutations the injector applies to them."""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path
from typing import Any

from scitrace.engines.scholarly import RegistryRoute, WorkRecord, registry_from_json

ROUTE_NAMES = ("crossref", "openalex", "pubmed", "europepmc")

FAKE_SURNAMES = ["Okonkwo", "Lindqvist", "Baradaran", "Tanaka", "Moreau", "Delgado", "Varga"]
FAKE_TITLES = [
    "Circadian modulation of hepatic lipid droplet turnover in zebrafish larvae",
    "A microfluidic assay for shear-dependent platelet margination in whole blood",
    "Oscillatory calcium signatures predict regenerative outcome in axolotl limb buds",
    "Thermal tolerance plasticity of intertidal copepods under diel pH cycles",
]
FAKE_JOURNALS = [
    ("Nat. Commun.", "Nature Communications"),
    ("J. Cell Biol.", "Journal of Cell Biology"),
]


def registry_path() -> Path:
    return Path(str(resources.files("scitrace.bench").joinpath("data/works.json")))


def load_registry() -> list[dict[str, Any]]:
    return json.loads(registry_path().read_text())


def registry_routes() -> list[RegistryRoute]:
    works: list[WorkRecord] = registry_from_json(registry_path())
    return [RegistryRoute(name, works) for name in ROUTE_NAMES]


def _initials(given: str) -> str:
    parts = re.split(r"[\s\-]+", given.strip())
    return " ".join(f"{p[0]}." for p in parts if p and p[0].isalpha())


def format_reference(entry: dict[str, Any]) -> str:
    """'Harris, C. R. et al. Array programming with NumPy. Nature 585, 357–362 (2020).'"""
    authors = entry["authors"]
    names = [f"{a['family']}, {_initials(a['given'])}".rstrip(", ") for a in authors]
    if len(names) > 5:
        who = f"{names[0]} et al."
    elif len(names) > 1:
        who = ", ".join(names[:-1]) + " & " + names[-1]
    else:
        who = names[0]
    title = entry["title"].rstrip(".")
    venue = entry.get("journal_abbrev") or entry.get("journal") or ""
    pages = (entry.get("pages") or "").replace("\u2013", "-")  # base-14 fonts lack the en dash
    text = f"{who} {title}. {venue} {entry.get('volume') or ''}, {pages} ({entry['year']})."
    text = re.sub(r"\s+,", ",", re.sub(r"\s+", " ", text))
    if entry.get("with_doi") and entry.get("doi"):
        text += f" https://doi.org/{entry['doi']}"
    return text


def pick_references(rng, n: int = 8) -> list[dict[str, Any]]:
    pool = [w for w in load_registry() if not w.get("is_retracted")]
    idx = rng.choice(len(pool), size=min(n, len(pool)), replace=False)
    out = []
    for k, i in enumerate(idx):
        entry = dict(pool[int(i)])
        entry["with_doi"] = k % 2 == 0
        out.append(entry)
    return out


def fabricated_reference(rng) -> dict[str, Any]:
    fam = [FAKE_SURNAMES[int(i)] for i in rng.choice(len(FAKE_SURNAMES), size=3, replace=False)]
    abbrev, full = FAKE_JOURNALS[int(rng.integers(0, len(FAKE_JOURNALS)))]
    first = int(rng.integers(100, 9000))
    return {
        "doi": None,
        "title": FAKE_TITLES[int(rng.integers(0, len(FAKE_TITLES)))],
        "authors": [{"family": f, "given": "A. B."} for f in fam],
        "year": int(rng.integers(2014, 2022)),
        "journal": full,
        "journal_abbrev": abbrev,
        "volume": str(int(rng.integers(5, 40))),
        "pages": f"{first}-{first + int(rng.integers(5, 15))}",
        "with_doi": False,
        "fabricated": True,
    }


def retracted_reference(rng) -> dict[str, Any]:
    entry = dict(next(w for w in load_registry() if w.get("is_retracted")))
    entry["title"] = re.sub(r"^RETRACTED:\s*", "", entry["title"])  # as the authors cited it
    entry["with_doi"] = bool(rng.integers(0, 2))
    return entry


def unused_doi(rng, used: set[str]) -> str:
    pool = [w["doi"] for w in load_registry() if w["doi"] not in used and not w.get("is_retracted")]
    return pool[int(rng.integers(0, len(pool)))]


def write_manuscript(path: Path, captions: list[str], references: list[dict[str, Any]]) -> None:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    width = page.rect.width - 144
    y = 72.0

    def line(text: str, size: float = 9, bold: bool = False) -> None:
        nonlocal page, y
        if y > 740:
            page = doc.new_page()
            y = 72.0
        page.insert_text((72, y), text, fontsize=size, fontname="hebo" if bold else "helv")
        y += size + 7

    def paragraph(text: str, size: float = 9) -> None:
        nonlocal page, y
        rect = pymupdf.Rect(72, y - size, 72 + width, y + 400)
        height = _needed_height(text, width, size)
        if y + height > 760:
            page = doc.new_page()
            y = 72.0
            rect = pymupdf.Rect(72, y - size, 72 + width, y + 400)
        page.insert_textbox(rect, text, fontsize=size, fontname="helv", align=0)
        y += height + 6

    line("Synthetic manuscript for SciTRACE benchmark", 14, bold=True)
    y += 6
    line("Introduction", 11, bold=True)
    cites = ", ".join(str(i + 1) for i in range(min(3, len(references))))
    paragraph(
        f"Array and scientific computing libraries underpin the analysis [{cites}]. "
        "Earlier tools established the workflow used here "
        f"[{min(4, len(references))}, {len(references)}]."
    )
    line("Methods", 11, bold=True)
    paragraph(
        "Each group was measured independently; no derived variables are reported. "
        "Figures were assembled from the source data without reuse."
    )
    for cap in captions:
        paragraph(cap)
    line("References", 11, bold=True)
    for i, entry in enumerate(references, start=1):
        paragraph(f"{i}. {format_reference(entry)}")
    doc.save(path)
    doc.close()


def _needed_height(text: str, width: float, size: float) -> float:
    import pymupdf

    chars_per_line = max(20, int(width / (size * 0.5)))
    n_lines = 0
    for para in text.split("\n"):
        n_lines += max(1, -(-len(para) // chars_per_line))
    return n_lines * (size * 1.25) + pymupdf.TEXT_ALIGN_LEFT * 0
