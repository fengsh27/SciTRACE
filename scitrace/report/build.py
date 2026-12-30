"""Deterministic report builder (plan 6): per-module TSVs, audit_findings.xlsx,
full_audit_report.html and executive_summary.md. Every number comes from findings and
manifest; prose comes from the findings as written by templates, interpreter and verifier."""

from __future__ import annotations

import csv
import json
import platform
from collections import Counter
from datetime import UTC, datetime
from importlib import metadata, resources
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from scitrace.report.findings_io import TSV_COLUMNS, location_str, read_findings
from scitrace.schemas.findings import Finding
from scitrace.schemas.manifest import Manifest

MODULE_TSV = {
    "DATA": "data_duplication_report.tsv",
    "RNG": "random_pattern_report.tsv",
    "IMG": "image_similarity_report.tsv",
    "CIT": "citation_verification_report.tsv",
    "MAP": "claim_evidence_mapping.tsv",
}
MODULE_TITLE = {
    "DATA": "Data duplication and mathematical relationships",
    "RNG": "Random-number generation forensics",
    "IMG": "Image duplication",
    "CIT": "Citation verification",
    "MAP": "Evidence mapping",
}
SEVERITY_ORDER = ["critical", "major", "moderate", "minor", "informational"]
STATUS_ORDER = ["discrepancy", "review", "unassessable", "consistent"]


def _row(f: Finding) -> dict[str, Any]:
    return {
        "finding_id": f.finding_id,
        "module": f.module,
        "detector": f.detector or "",
        "status": f.status,
        "code": f.code,
        "severity": f.severity,
        "confidence": f.confidence,
        "verification": f.verification,
        "title": f.title,
        "locations": "; ".join(location_str(loc) for loc in f.locations),
        "description": f.description,
        "alternative_explanations": " | ".join(f.alternative_explanations),
        "recommended_action": f.recommended_action,
        "quantitative_evidence": json.dumps([q.values for q in f.quantitative_evidence]),
        "engine_result_ids": ",".join(f.engine_result_ids),
    }


def write_module_tsvs(findings: list[Finding], out: Path) -> list[Path]:
    paths = []
    for module, name in MODULE_TSV.items():
        rows = [_row(f) for f in findings if f.module == module]
        path = out / name
        with path.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=TSV_COLUMNS, delimiter="\t")
            w.writeheader()
            w.writerows(rows)
        paths.append(path)
    return paths


def _sort_key(f: Finding) -> tuple[int, int, str]:
    return (STATUS_ORDER.index(f.status), SEVERITY_ORDER.index(f.severity), f.finding_id)


def coverage_summary(manifest: Manifest, audit: Path) -> dict[str, Any]:
    cov: dict[str, Any] = {
        "files": len(manifest.files),
        "workbooks": manifest.coverage.workbooks,
        "sheets": manifest.coverage.sheets,
        "csv_files": manifest.coverage.csv_files,
        "images": manifest.coverage.images,
        "pdf_pages": manifest.coverage.pdf_pages,
    }
    doc = audit / "parsed" / "document.json"
    if doc.exists():
        d = json.loads(doc.read_text())
        cov.update(
            manuscript_format=d.get("format"),
            captions=len(d.get("captions", [])),
            references=len(d.get("references", [])),
            citation_contexts=len(d.get("citations", [])),
        )
    panels = audit / "parsed" / "panels.json"
    if panels.exists():
        p = json.loads(panels.read_text())
        cov.update(figure_images=len(p.get("images", [])), panels=len(p.get("panels", [])))
    blocks = audit / "parsed" / "blocks.json"
    if blocks.exists():
        b = json.loads(blocks.read_text())
        items = b.get("blocks", b) if isinstance(b, dict) else b
        cov["numeric_blocks"] = len(items)
    resolved = audit / "parsed" / "references_resolved.json"
    if resolved.exists():
        r = json.loads(resolved.read_text())
        cov["references_resolved"] = r["counts"].get("resolved", 0) + r["counts"].get("mismatch", 0)
    claims = audit / "citation_evidence" / "claims.json"
    if claims.exists():
        c = json.loads(claims.read_text())
        cov.update(claim_pairs=c["n_claims"], claim_codes=c["counts"])
    summary = audit / "audit_summary.json"
    if summary.exists():
        cov["notes"] = json.loads(summary.read_text()).get("notes", [])
    return cov


def summarize(findings: list[Finding]) -> dict[str, Any]:
    by_status = Counter(f.status for f in findings)
    by_module = {
        m: Counter(f.status for f in findings if f.module == m)
        for m in MODULE_TSV
        if any(f.module == m for f in findings)
    }
    reportable = [f for f in findings if f.status in ("discrepancy", "review")]
    by_severity = Counter(f.severity for f in reportable)
    headline = sorted([f for f in findings if f.status == "discrepancy"], key=_sort_key)[:12]
    return {
        "n": len(findings),
        "by_status": dict(by_status),
        "by_module": {m: dict(c) for m, c in by_module.items()},
        "by_severity": {s: by_severity.get(s, 0) for s in SEVERITY_ORDER},
        "headline": headline,
        "verified": sum(1 for f in findings if f.verification == "confirmed_independent"),
        "refuted": sum(1 for f in findings if f.verification == "refuted"),
    }


def tool_versions() -> dict[str, str]:
    out = {"python": platform.python_version()}
    for pkg in ("scitrace", "numpy", "pandas", "opencv-python-headless", "pymupdf", "anthropic"):
        try:
            out[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            pass
    return out


def write_xlsx(
    findings: list[Finding], summary: dict[str, Any], coverage: dict[str, Any], out: Path
) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["SciTRACE audit summary"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([])
    ws.append(["Findings", summary["n"]])
    for k, v in summary["by_status"].items():
        ws.append([f"  {k}", v])
    ws.append([])
    ws.append(["Reportable by severity"])
    for k, v in summary["by_severity"].items():
        ws.append([f"  {k}", v])
    ws.append([])
    ws.append(["Coverage"])
    for k, v in coverage.items():
        if isinstance(v, dict | list):
            v = json.dumps(v)
        ws.append([f"  {k}", v])
    fill = {
        "discrepancy": PatternFill("solid", fgColor="F8D7DA"),
        "review": PatternFill("solid", fgColor="FFF3CD"),
        "unassessable": PatternFill("solid", fgColor="E2E3E5"),
        "consistent": PatternFill("solid", fgColor="D4EDDA"),
    }

    def sheet(title: str, items: list[Finding]) -> None:
        w = wb.create_sheet(title[:31])
        w.append(TSV_COLUMNS)
        for c in w[1]:
            c.font = Font(bold=True)
        for f in sorted(items, key=_sort_key):
            r = _row(f)
            w.append([r[c] for c in TSV_COLUMNS])
            w.cell(row=w.max_row, column=4).fill = fill[f.status]
        for i, col in enumerate(TSV_COLUMNS, start=1):
            width = 14 if col not in ("title", "description", "alternative_explanations") else 60
            w.column_dimensions[get_column_letter(i)].width = width
        for row in w.iter_rows(min_row=2):
            for c in row:
                c.alignment = Alignment(wrap_text=True, vertical="top")
        w.freeze_panes = "A2"

    sheet("Findings", findings)
    for m in MODULE_TSV:
        items = [f for f in findings if f.module == m]
        if items:
            sheet(MODULE_TITLE[m][:31], items)
    path = out / "audit_findings.xlsx"
    wb.save(path)
    return path


def _env() -> Environment:
    folder = Path(str(resources.files("scitrace.report").joinpath("templates")))
    return Environment(loader=FileSystemLoader(str(folder)), autoescape=select_autoescape(["html"]))


def _evidence_map_rows(audit: Path) -> list[dict[str, Any]]:
    p = audit / "parsed" / "evidence_map.json"
    return json.loads(p.read_text()).get("rows", []) if p.exists() else []


def build_report(audit_dir: Path | str, *, title: str | None = None) -> dict[str, Path]:
    audit = Path(audit_dir)
    manifest = Manifest.model_validate_json((audit / "manifest.json").read_text())
    findings = read_findings(audit)
    out = audit
    paths: dict[str, Path] = {}
    for p in write_module_tsvs(findings, out):
        paths[p.name] = p
    summary = summarize(findings)
    coverage = coverage_summary(manifest, audit)
    paths["audit_findings.xlsx"] = write_xlsx(findings, summary, coverage, out)
    emap_rows = _evidence_map_rows(audit)
    if emap_rows:
        with (out / "claim_evidence_mapping.tsv").open("w", newline="") as fh:
            keys = [
                "kind",
                "fig_id",
                "panel",
                "file",
                "sheet",
                "range",
                "status",
                "text",
                "rationale",
            ]
            w = csv.DictWriter(fh, fieldnames=keys, delimiter="\t", extrasaction="ignore")
            w.writeheader()
            w.writerows(emap_rows)
    ctx = {
        "title": title or f"SciTRACE audit: {Path(manifest.bundle_path).name}",
        "generated": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "manifest": manifest,
        "coverage": coverage,
        "summary": summary,
        "findings": sorted(findings, key=_sort_key),
        "modules": [
            (m, MODULE_TITLE[m], sorted([f for f in findings if f.module == m], key=_sort_key))
            for m in MODULE_TSV
            if any(f.module == m for f in findings)
        ],
        "emap": emap_rows,
        "tools": tool_versions(),
        "location_str": location_str,
        "module_tsv": MODULE_TSV,
    }
    env = _env()
    html = env.get_template("report.html.j2").render(**ctx)
    paths["full_audit_report.html"] = out / "full_audit_report.html"
    paths["full_audit_report.html"].write_text(html)
    md = env.get_template("executive_summary.md.j2").render(**ctx)
    paths["executive_summary.md"] = out / "executive_summary.md"
    paths["executive_summary.md"].write_text(md)
    return paths
