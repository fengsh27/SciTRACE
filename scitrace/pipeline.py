"""Full audit pipeline (design 2): engines, evidence map, claim judge, interpreter, verifier,
report. Each LLM stage is optional and fails open: a stage that cannot run leaves the template
findings as they are and records a note."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scitrace.config import Settings
from scitrace.engines.runner import AuditSummary, run_data_audit
from scitrace.report.findings_io import write_findings
from scitrace.schemas.document import Document
from scitrace.schemas.findings import Finding


@dataclass
class PipelineResult:
    summary: AuditSummary
    findings: list[Finding]
    stages: dict[str, Any] = field(default_factory=dict)
    report_paths: dict[str, Path] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _client(settings: Settings, audit: Path, notes: list[str]):
    if not settings.llm.enabled:
        return None
    try:
        from scitrace.llm import make_client

        return make_client(settings.llm, log_path=audit / "llm_calls.jsonl")
    except Exception as exc:  # noqa: BLE001
        notes.append(f"LLM unavailable: {type(exc).__name__}: {exc}")
        return None


def _document(audit: Path) -> Document | None:
    p = audit / "parsed" / "document.json"
    return Document.model_validate_json(p.read_text()) if p.exists() else None


def run_pipeline(
    audit_dir: Path | str,
    settings: Settings,
    *,
    client: Any | None = None,
    citation_routes: list | None = None,
    build_report: bool = True,
) -> PipelineResult:
    audit = Path(audit_dir)
    notes: list[str] = []
    stages: dict[str, Any] = {}
    # 1. deterministic engines (+ citation identity; the claim judge runs inside when the LLM
    #    is enabled and no client was injected)
    summary = run_data_audit(audit, settings, citation_routes=citation_routes)
    findings = list(summary.findings)
    notes.extend(summary.notes)
    client = client if client is not None else _client(settings, audit, notes)
    document = _document(audit)

    # 2. evidence map (deterministic sheet links always; declarations need the LLM)
    emap = None
    if settings.agents.mapper:
        from scitrace.mapping.mapper import (
            apply_evidence_map,
            build_evidence_map,
            sheets_from_blocks,
            write_evidence_map,
        )

        if document is not None:
            try:
                emap = build_evidence_map(
                    document, sheets_from_blocks(audit), client, effort=settings.llm.effort_mapper
                )
            except Exception as exc:  # noqa: BLE001
                notes.append(f"mapper failed: {type(exc).__name__}: {exc}")
                emap = build_evidence_map(document, sheets_from_blocks(audit), None)
            write_evidence_map(emap, audit)
            changes = apply_evidence_map(findings, emap)
            stages["mapper"] = {
                "rows": len(emap.rows),
                "declarations": sum(1 for r in emap.rows if r.kind != "caption_sheet"),
                "changes": changes,
            }
        else:
            stages["mapper"] = {"skipped": "no parsed manuscript"}

    captions = {c.fig_id: c.text for c in document.captions} if document else {}
    reportable = [f for f in findings if f.status in ("discrepancy", "review")]
    cap = settings.agents.max_findings_per_stage

    # 3. interpreter
    if settings.agents.interpreter and client is not None and reportable:
        from scitrace.agents.interpreter import interpret

        targets = reportable[:cap] if cap else reportable
        try:
            stages["interpreter"] = interpret(
                client,
                targets,
                captions,
                emap,
                effort=settings.llm.effort_interpreter,
                batch_size=settings.agents.interpreter_batch,
            )
        except Exception as exc:  # noqa: BLE001
            notes.append(f"interpreter failed: {type(exc).__name__}: {exc}")
    elif settings.agents.interpreter and client is None:
        stages["interpreter"] = {"skipped": "LLM disabled or unavailable"}

    # 4. verifier
    if settings.agents.verifier and client is not None:
        from scitrace.agents.audit_tools import AuditTools
        from scitrace.agents.verifier import select_for_verification, verify_finding

        chosen = select_for_verification(
            findings, settings.agents.verifier_statuses, settings.agents.verifier_min_severity, cap
        )
        tools = AuditTools(audit)
        verdicts: dict[str, int] = {}
        for f in chosen:
            try:
                rec = verify_finding(
                    client,
                    tools,
                    f,
                    effort=settings.llm.effort_verifier,
                    max_turns=settings.agents.verifier_max_turns,
                )
                verdicts[rec["verdict"]] = verdicts.get(rec["verdict"], 0) + 1
            except Exception as exc:  # noqa: BLE001
                notes.append(f"verifier failed on {f.finding_id}: {type(exc).__name__}: {exc}")
        stages["verifier"] = {"examined": len(chosen), "verdicts": verdicts}
    elif settings.agents.verifier and client is None:
        stages["verifier"] = {"skipped": "LLM disabled or unavailable"}

    write_findings(findings, audit)
    summary_path = audit / "audit_summary.json"
    data = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    data.update(stages=stages, notes=data.get("notes", []) + notes, n_findings=len(findings))
    summary_path.write_text(json.dumps(data, indent=2, default=str))

    paths: dict[str, Path] = {}
    if build_report:
        from scitrace.report.build import build_report as _build

        paths = _build(audit)
    return PipelineResult(summary, findings, stages, paths, notes)
