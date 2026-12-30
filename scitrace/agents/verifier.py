"""Verifier (plan 5, design 2.1): a second look at each discrepancy by an agent that did not find
it. It can read the bundle through read-only tools, recompute the comparison with an independent
implementation, and must name the alternative explanations it tested. It returns a verification
verdict, final confidence and severity, and a note; it never changes a number in the finding."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from scitrace.agents.audit_tools import TOOL_SPECS, AuditTools
from scitrace.agents.interpreter import allowed_numbers, unknown_numbers
from scitrace.schemas.findings import Finding

Verdict = Literal["confirmed_independent", "refuted", "partial", "unverified"]
Severity = Literal["informational", "minor", "moderate", "major", "critical"]
Confidence = Literal["low", "moderate", "high", "confirmed"]

SYSTEM = """You are the independent verification agent of a scientific integrity audit. Another
component reported a candidate finding. Your job is to challenge it, not to defend it.
You have read-only tools over the audited bundle. Use them: recompute the comparison with
compare_ranges or compare_panels where the finding is about numbers or images, read the captions
and methods for a declared explanation (shared control, re-plotted data, normalization, same field
in several channels, simulated data), and for citations read the reference record and the citing
sentences. Then decide:
- confirmed_independent: your recomputation or reading reproduces the observation and the
  alternatives you tested do not explain it;
- refuted: the observation does not hold on recomputation, or the manuscript declares it
  (e.g. a shared control is stated in the caption);
- partial: the observation holds but a declared or likely explanation covers part of it;
- unverified: you could not test it with the tools available.
Also give final severity (informational, minor, moderate, major, critical) and confidence (low,
moderate, high, confirmed: only after an independent recomputation agreed). Severity and
confidence are independent. Never infer intent. Use only numbers that appear in the finding or
in tool results. Write a short note (two to four sentences) naming the checks you made and the
alternatives you considered."""


class Verification(BaseModel):
    verdict: Verdict
    severity: Severity
    confidence: Confidence
    note: str = Field(description="What was checked and what it showed; no new numbers")
    checks: list[str] = Field(description="One short line per check performed")
    alternatives_tested: list[str] = Field(default_factory=list)


def _finding_text(f: Finding) -> str:
    return json.dumps(
        {
            "finding_id": f.finding_id,
            "module": f.module,
            "detector": f.detector,
            "status": f.status,
            "code": f.code,
            "title": f.title,
            "description": f.description,
            "quantitative_evidence": [q.values for q in f.quantitative_evidence],
            "locations": [loc.model_dump(exclude_none=True) for loc in f.locations[:8]],
            "alternative_explanations": f.alternative_explanations,
            "template_severity": f.severity,
            "template_confidence": f.confidence,
        },
        indent=1,
        default=str,
    )


def _hint(f: Finding) -> str:
    if f.module == "DATA" and len(f.locations) >= 2:
        a, b = f.locations[0], f.locations[1]
        if a.range and b.range:
            return (
                f"Start with compare_ranges on {a.sheet}!{a.range} versus {b.sheet}!{b.range}, "
                "then read the captions of the figures these sheets feed."
            )
    if f.module == "IMG":
        ids = [loc.image_id for loc in f.locations if loc.image_id]
        if len(ids) >= 2:
            return (
                f"Start with compare_panels on {ids[0]} and {ids[1]}, then get_caption for "
                "their figures."
            )
    if f.module == "CIT":
        idx = [loc.ref_index for loc in f.locations if loc.ref_index is not None]
        if idx:
            return f"Start with get_reference({idx[0]}) and get_citation_context({idx[0]})."
    if f.module == "RNG":
        return (
            "Read the caption and search the methods for 'simulat', 'generated', 'random' and "
            "the measurement described."
        )
    return "Use the tools you need."


def verify_finding(
    client: Any, tools: AuditTools, f: Finding, *, effort: str = "high", max_turns: int = 6
) -> dict[str, Any]:
    """Runs the tool loop, then asks for the structured verdict. Returns the record stored in
    finding.llm_review['verifier'] and applies verdict, severity and confidence to the finding."""
    user = (
        f"Finding to verify:\n{_finding_text(f)}\n\nHint: {_hint(f)}\n"
        "When you have finished your checks, summarize what you found in prose; the structured "
        "verdict is requested next."
    )
    tools.calls = []
    transcript: list[dict[str, Any]] = []
    prose = ""
    try:
        prose, transcript = client.run_tools(
            stage="verifier",
            system=SYSTEM,
            user=user,
            tools=TOOL_SPECS,
            handler=tools.call,
            effort=effort,
            max_turns=max_turns,
        )
    except Exception as exc:  # noqa: BLE001 - fall back to a single structured call
        prose = f"(tool loop unavailable: {type(exc).__name__})"
    verdict_user = (
        f"Finding:\n{_finding_text(f)}\n\nTool calls and results:\n"
        + json.dumps(transcript, default=str)[:30000]
        + f"\n\nYour analysis so far:\n{prose}\n\nReturn the structured verdict."
    )
    v: Verification = client.complete_structured(
        stage="verifier_verdict",
        system=SYSTEM,
        user=verdict_user,
        schema=Verification,
        effort=effort,
    )
    allowed = allowed_numbers(f)
    for t in transcript:
        allowed |= {n for n in _numbers_in_json(t.get("result", ""))}
    bad = unknown_numbers(" ".join([v.note, *v.checks]), allowed)
    record = {
        "verdict": v.verdict,
        "severity": v.severity,
        "confidence": v.confidence,
        "note": v.note if not bad else f"{v.note} [numbers not traceable to tools: {sorted(bad)}]",
        "checks": v.checks,
        "alternatives_tested": v.alternatives_tested,
        "tool_calls": [{"tool": t["tool"], "args": t["args"]} for t in transcript],
        "previous": {
            "verification": f.verification,
            "severity": f.severity,
            "confidence": f.confidence,
        },
    }
    f.verification = v.verdict
    f.severity = v.severity
    f.confidence = (
        v.confidence if v.verdict != "unverified" else min_conf(f.confidence, v.confidence)
    )
    if v.verdict == "refuted":
        f.status = "consistent" if v.severity == "informational" else "review"
    f.llm_review = {**(f.llm_review or {}), "verifier": record}
    return record


def min_conf(a: str, b: str) -> str:
    order = ["low", "moderate", "high", "confirmed"]
    return order[min(order.index(a), order.index(b))]


def _numbers_in_json(text: str) -> set[str]:
    from scitrace.agents.interpreter import numbers_in

    return numbers_in(text)


def select_for_verification(
    findings: list[Finding], statuses: list[str], min_severity: str, cap: int | None
) -> list[Finding]:
    order = ["informational", "minor", "moderate", "major", "critical"]
    chosen = [
        f
        for f in findings
        if f.status in statuses and order.index(f.severity) >= order.index(min_severity)
    ]
    chosen.sort(key=lambda f: (-order.index(f.severity), f.finding_id))
    return chosen[:cap] if cap else chosen
