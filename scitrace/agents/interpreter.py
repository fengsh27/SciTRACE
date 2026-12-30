"""Interpreter (design 2.1): turns template findings into readable prose with alternative
explanations and a recommended action, and proposes severity and confidence.

Guard: every number in the LLM's prose must already occur in the finding (title, description,
quantitative evidence, locations). A reply that introduces a number is rejected; the template
prose stays. Proposals are recorded, not applied: the verifier or the template grade decides.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from scitrace.schemas.evidence import EvidenceMap
from scitrace.schemas.findings import Finding

Severity = Literal["informational", "minor", "moderate", "major", "critical"]
Confidence = Literal["low", "moderate", "high", "confirmed"]

NUMBER_RE = re.compile(r"(?<![A-Za-z_\-])[-+]?\d+(?:[.,]\d+)*(?:[eE][-+]?\d+)?")


class Interpretation(BaseModel):
    finding_id: str
    description: str = Field(
        description="Two to five sentences; quote only numbers present in the input"
    )
    alternative_explanations: list[str] = Field(description="Two to four concrete alternatives")
    recommended_action: str
    proposed_severity: Severity
    proposed_confidence: Confidence
    justification: str = Field(description="One sentence on severity and confidence")


class InterpretationBatch(BaseModel):
    items: list[Interpretation]


SYSTEM = """You write the finding records of a scientific integrity audit. For each finding you
receive the engine's template text, its quantitative evidence, its locations, and the related
captions and declarations from the manuscript.
Rules:
- Describe what was measured and where, in plain prose a reviewer can act on. Never state or
  imply intent; a duplication, a pattern or a similarity is technical evidence with alternatives.
- Use only numbers that appear in the input. Do not compute, round, convert or add any number.
- Alternative explanations must be concrete for this finding (shared control named in the
  caption, repeated axis, tool export, same field in two channels, abstract-only evidence).
- Severity (plan 6.3): informational, minor (local reporting issue), moderate (affects part of
  an analysis), major (affects key evidence or a claim), critical (core evidence chain).
  Confidence: low (candidate), moderate (quantitative evidence, alternatives remain),
  high (reproducible, few alternatives), confirmed (explicitly verified). Keep them independent.
- Keep the finding_id exactly as given."""


def numbers_in(text: str) -> set[str]:
    out = set()
    text = re.sub(r"(?<=\d)[-\u2013](?=\d)", " ", text)  # ranges and dates: 357-362, 2024-12-01
    for m in NUMBER_RE.finditer(text):
        tok = m.group(0).replace(",", "")
        try:
            val = float(tok)
        except ValueError:
            continue
        out.add(f"{val:.6g}")
    return out


def _digit_runs(text: str) -> set[str]:
    """Every digit run, including those glued to letters (AS1574 -> 1574): the allowed set may
    be generous, the guard only has to block numbers that appear nowhere in the finding."""
    return {f"{float(d):.6g}" for d in re.findall(r"\d+(?:\.\d+)?", text)}


def allowed_numbers(f: Finding) -> set[str]:
    allowed: set[str] = set()
    allowed |= numbers_in(f.title) | numbers_in(f.description)
    allowed |= _digit_runs(f.title) | _digit_runs(f.description)
    for a in f.alternative_explanations:
        allowed |= numbers_in(a)
    for q in f.quantitative_evidence:
        for v in q.values.values():
            if isinstance(v, int | float) and not isinstance(v, bool):
                allowed.add(f"{float(v):.6g}")
                allowed.add(f"{round(float(v), 2):.6g}")
                allowed.add(f"{round(float(v), 3):.6g}")
            elif isinstance(v, str):
                allowed |= numbers_in(v)
    for loc in f.locations:
        for part in (loc.file, loc.sheet, loc.range, loc.fig_id, loc.image_id):
            if part:
                allowed |= numbers_in(part) | _digit_runs(part)
        if loc.ref_index is not None:
            allowed.add(f"{float(loc.ref_index):.6g}")
        if loc.page is not None:
            allowed.add(f"{float(loc.page):.6g}")
        if loc.bbox:
            allowed |= {f"{float(b):.6g}" for b in loc.bbox}
    allowed |= {f"{float(x):.6g}" for x in range(0, 13)}  # small counts: "two panels", "3 of 4"
    allowed |= {"100"}
    return allowed


def unknown_numbers(text: str, allowed: set[str]) -> set[str]:
    return {n for n in numbers_in(text) if n not in allowed}


def _context_for(f: Finding, captions: dict[str, str], emap: EvidenceMap | None) -> str:
    figs = {loc.fig_id for loc in f.locations if loc.fig_id}
    parts = []
    for fig in sorted(figs):
        if fig in captions:
            parts.append(f"Caption {fig}: {captions[fig][:1200]}")
    if emap:
        rel = [
            r
            for r in emap.rows
            if r.kind != "caption_sheet" and (r.fig_id is None or r.fig_id in figs)
        ]
        for r in rel[:6]:
            parts.append(f"Declaration ({r.kind}, {r.status}): {r.text}")
    extra = (f.llm_review or {}).get("evidence_map") or []
    for h in extra[:3]:
        parts.append(f"Matched declaration: {h.get('text')}")
    return "\n".join(parts) if parts else "No caption or declaration is linked to this finding."


def _finding_block(f: Finding, captions: dict[str, str], emap: EvidenceMap | None) -> str:
    ev = [q.values for q in f.quantitative_evidence]
    locs = [loc.model_dump(exclude_none=True) for loc in f.locations[:8]]
    return (
        f"finding_id: {f.finding_id}\nmodule/detector: {f.module}/{f.detector}\n"
        f"status: {f.status}\n"
        f"code: {f.code}\ntemplate severity: {f.severity}; template confidence: {f.confidence}\n"
        f"title: {f.title}\ntemplate description: {f.description}\n"
        f"template alternatives: {json.dumps(f.alternative_explanations)}\n"
        f"quantitative evidence: {json.dumps(ev)}\nlocations: {json.dumps(locs)}\n"
        f"manuscript context:\n{_context_for(f, captions, emap)}\n"
    )


def interpret(
    client: Any,
    findings: list[Finding],
    captions: dict[str, str],
    emap: EvidenceMap | None,
    *,
    effort: str = "medium",
    batch_size: int = 5,
) -> dict[str, Any]:
    """Rewrites prose in place for findings whose reply passes the number guard."""
    stats = {"interpreted": 0, "rejected_numbers": 0, "missing": 0, "calls": 0}
    for start in range(0, len(findings), batch_size):
        batch = findings[start : start + batch_size]
        user = "Findings:\n\n" + "\n---\n".join(_finding_block(f, captions, emap) for f in batch)
        result: InterpretationBatch = client.complete_structured(
            stage="interpreter", system=SYSTEM, user=user, schema=InterpretationBatch, effort=effort
        )
        stats["calls"] += 1
        by_id = {i.finding_id: i for i in result.items}
        for f in batch:
            item = by_id.get(f.finding_id)
            if item is None:
                stats["missing"] += 1
                continue
            allowed = allowed_numbers(f)
            text = " ".join(
                [item.description, *item.alternative_explanations, item.recommended_action]
            )
            bad = unknown_numbers(text, allowed)
            review = dict(f.llm_review or {})
            review["interpreter"] = {
                "proposed_severity": item.proposed_severity,
                "proposed_confidence": item.proposed_confidence,
                "justification": item.justification,
                "accepted": not bad,
                "rejected_numbers": sorted(bad),
            }
            f.llm_review = review
            if bad:
                stats["rejected_numbers"] += 1
                continue
            f.description = item.description
            f.alternative_explanations = item.alternative_explanations
            f.recommended_action = item.recommended_action
            stats["interpreted"] += 1
    return stats
