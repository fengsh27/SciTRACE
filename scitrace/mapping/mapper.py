"""Light evidence map (plan 3, design S9): which sheet feeds which panel, and what the manuscript
declares about shared controls, derived or simulated variables and sample sizes.

Sheet-to-caption links are matched by name here (deterministic); the LLM only reads captions and
methods for declarations, and every row it returns must be a verbatim span of the manuscript.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from scitrace.schemas.document import Document
from scitrace.schemas.evidence import EvidenceMap, EvidenceRow
from scitrace.schemas.findings import Finding

FIG_TOKEN_RE = re.compile(
    r"(?:supp(?:lementary)?\.?\s*|s|ed\s*|extended data\s*)?(?:fig(?:ure)?s?\.?|table)\s*"
    r"(s)?\s*(\d+)\s*([a-z](?:[,\- ]*[a-z])*)?(?![a-z])",
    re.I,
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u2010", "-")).strip().lower()


def sheet_to_fig(sheet: str) -> tuple[str, list[str]] | None:
    """'Figure 3b' -> ('Fig3', ['b']); 'Source Data Fig. S2a-c' -> ('FigS2', ['a','b','c'])."""
    m = FIG_TOKEN_RE.search(sheet)
    if not m:
        return None
    head = m.group(0).lower()
    supp = bool(m.group(1)) or bool(re.match(r"\s*(supp|s\s*fig|sfig)", head))
    ext = bool(re.match(r"\s*(ed\s|extended data)", head))
    kind = "Table" if "table" in head else "Fig"
    fig_id = f"{kind}{'S' if supp else ('ED' if ext else '')}{m.group(2)}"
    panels: list[str] = []
    if m.group(3):
        letters = re.findall(r"[a-z]", m.group(3).lower())
        if "-" in m.group(3) and len(letters) == 2:
            panels = [chr(c) for c in range(ord(letters[0]), ord(letters[1]) + 1)]
        else:
            panels = letters
    return fig_id, panels


def map_sheets(document: Document, sheets: list[tuple[str, str]]) -> list[EvidenceRow]:
    """Deterministic caption_sheet rows from sheet names that name a figure."""
    rows: list[EvidenceRow] = []
    fig_ids = {c.fig_id for c in document.captions}
    for file, sheet in sheets:
        hit = sheet_to_fig(sheet)
        if not hit:
            continue
        fig_id, panels = hit
        status = "confirmed" if fig_id in fig_ids else "inferred"
        if panels:
            for p in panels:
                rows.append(
                    EvidenceRow(
                        kind="caption_sheet",
                        fig_id=fig_id,
                        panel=p,
                        file=file,
                        sheet=sheet,
                        text=sheet,
                        status=status,
                        rationale="sheet name names the figure panel",
                    )
                )
        else:
            rows.append(
                EvidenceRow(
                    kind="caption_sheet",
                    fig_id=fig_id,
                    file=file,
                    sheet=sheet,
                    text=sheet,
                    status=status,
                    rationale="sheet name names the figure",
                )
            )
    return rows


class Declaration(BaseModel):
    kind: str = Field(description="shared_control | derived_var | simulated_var | sample_size")
    text: str = Field(description="Verbatim span from the caption or methods text")
    fig_id: str | None = Field(default=None, description="e.g. Fig2, FigS1; null if general")
    panel: str | None = None
    rationale: str = ""


class Declarations(BaseModel):
    rows: list[Declaration]


MAPPER_SYSTEM = """You read figure captions and the methods of a manuscript for an audit and
list the declarations an auditor needs before judging duplicated numbers or synthetic-looking
data. Return only verbatim spans (copy the text exactly; no paraphrase).
Kinds:
- shared_control: a statement that a control, baseline or reference group is shown or reused in
  more than one panel or figure ("the same control group is shown in a and c"; "data for WT are
  replotted from Fig. 2").
- derived_var: a variable computed from others ("fold change was calculated as ..."; "normalized
  to the mean of ..."; "ratio of ..."; "percentage of input").
- simulated_var: data that were simulated, generated, permuted or modelled rather than measured.
- sample_size: 'n = ...' statements with what n counts (mice, cells, fields, experiments).
Give fig_id as Fig1, Fig2, FigS1 ... when the span belongs to a caption or names a figure, else
null. Do not invent anything; an empty list is a valid answer."""


def _fig_label(fig_id: str) -> str:
    m = re.match(r"(Fig|Table)(S?)(\d+)", fig_id)
    if not m:
        return fig_id
    kind = "Supplementary Fig." if m.group(2) else "Fig."
    return f"{kind} {m.group(3)}" if m.group(1) == "Fig" else f"Table {m.group(3)}"


def llm_declarations(
    client: Any, document: Document, *, effort: str = "medium"
) -> list[EvidenceRow]:
    corpus: list[str] = []
    for c in document.captions:
        corpus.append(f"[{c.fig_id}] {c.text}")
    methods = next(
        (
            s.text
            for s in document.sections
            if s.id in ("methods", "materials_and_methods", "online_methods")
        ),
        "",
    )
    if methods:
        corpus.append("[METHODS] " + methods[:30000])
    if not corpus:
        return []
    result: Declarations = client.complete_structured(
        stage="mapper",
        system=MAPPER_SYSTEM,
        user="Captions and methods:\n\n" + "\n\n".join(corpus),
        schema=Declarations,
        effort=effort,
    )
    haystack = _norm("\n".join(c.text for c in document.captions) + "\n" + methods)
    rows: list[EvidenceRow] = []
    for d in result.rows:
        if d.kind not in ("shared_control", "derived_var", "simulated_var", "sample_size"):
            continue
        verbatim = len(d.text) >= 8 and _norm(d.text) in haystack
        rows.append(
            EvidenceRow(
                kind=d.kind,  # type: ignore[arg-type]
                fig_id=d.fig_id,
                panel=(d.panel or None),
                text=d.text,
                status="confirmed" if verbatim else "unresolved",
                rationale=d.rationale if verbatim else "span not found verbatim in the manuscript",
            )
        )
    return rows


def build_evidence_map(
    document: Document, sheets: list[tuple[str, str]], client: Any | None, *, effort: str = "medium"
) -> EvidenceMap:
    rows = map_sheets(document, sheets)
    if client is not None:
        rows.extend(llm_declarations(client, document, effort=effort))
    return EvidenceMap(rows=rows)


def write_evidence_map(emap: EvidenceMap, audit: Path) -> None:
    (audit / "parsed").mkdir(exist_ok=True)
    (audit / "parsed" / "evidence_map.json").write_text(emap.model_dump_json(indent=2))
    lines = ["kind\tfig_id\tpanel\tfile\tsheet\trange\tstatus\ttext\trationale"]
    for r in emap.rows:
        lines.append(
            "\t".join(
                str(x or "")
                for x in (
                    r.kind,
                    r.fig_id,
                    r.panel,
                    r.file,
                    r.sheet,
                    r.range,
                    r.status,
                    r.text.replace("\t", " ").replace("\n", " "),
                    r.rationale,
                )
            )
        )
    (audit / "evidence_map.tsv").write_text("\n".join(lines) + "\n")


def load_evidence_map(audit: Path) -> EvidenceMap | None:
    p = audit / "parsed" / "evidence_map.json"
    return EvidenceMap.model_validate_json(p.read_text()) if p.exists() else None


# -- applying the map to findings -------------------------------------------------------


def _figs_for_location(loc, emap: EvidenceMap) -> set[str]:
    figs: set[str] = set()
    if loc.fig_id:
        figs.add(loc.fig_id)
    for r in emap.rows:
        if r.kind == "caption_sheet" and r.file == loc.file and r.sheet == loc.sheet and r.fig_id:
            figs.add(r.fig_id)
    return figs


def apply_evidence_map(findings: list[Finding], emap: EvidenceMap) -> list[str]:
    """Use declarations as exclusion lists. Returns a log of what changed."""
    log: list[str] = []
    declared = {
        k: [r for r in emap.rows if r.kind == k and r.status == "confirmed"]
        for k in ("shared_control", "derived_var", "simulated_var")
    }
    for f in findings:
        if f.status not in ("discrepancy", "review"):
            continue
        figs: set[str] = set()
        for loc in f.locations:
            figs |= _figs_for_location(loc, emap)
        if figs:
            f.locations = list(f.locations)
            for loc in f.locations:
                if not loc.fig_id:
                    linked = _figs_for_location(loc, emap) - ({loc.fig_id} if loc.fig_id else set())
                    if len(linked) == 1:
                        loc.fig_id = next(iter(linked))
        hits: list[EvidenceRow] = []
        if f.module == "DATA" and f.detector in ("sequence", "reordered", "affine", "identifier"):
            hits = [r for r in declared["shared_control"] if r.fig_id is None or r.fig_id in figs]
            if hits:
                f.status = "review"
                f.severity = "minor"
                f.alternative_explanations = [
                    f'Declared shared control: "{hits[0].text}"'
                ] + f.alternative_explanations
                log.append(f"{f.finding_id}: demoted to review, declared shared control")
        if f.module == "DATA" and f.detector in ("derived", "affine"):
            hits = [r for r in declared["derived_var"] if r.fig_id is None or r.fig_id in figs]
            if hits and f.detector == "derived":
                f.status = "consistent"
                f.severity = "informational"
                f.description += f' The manuscript declares the derivation: "{hits[0].text}".'
                log.append(f"{f.finding_id}: consistent, derivation declared")
        if f.module == "RNG":
            hits = [r for r in declared["simulated_var"] if r.fig_id is None or r.fig_id in figs]
            if hits:
                f.severity = "informational" if f.status == "review" else "minor"
                f.alternative_explanations = [
                    f'Declared simulation: "{hits[0].text}"'
                ] + f.alternative_explanations
                log.append(f"{f.finding_id}: severity lowered, simulation declared")
        if hits:
            f.llm_review = {
                **(f.llm_review or {}),
                "evidence_map": [h.model_dump() for h in hits[:3]],
            }
    return log


def sheets_from_blocks(audit: Path) -> list[tuple[str, str]]:
    p = audit / "parsed" / "blocks.json"
    if not p.exists():
        return []
    data = json.loads(p.read_text())
    items = data.get("blocks", data) if isinstance(data, dict) else data
    return sorted({(b["file"], b["sheet"]) for b in items})
