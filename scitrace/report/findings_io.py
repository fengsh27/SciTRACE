"""Read and write findings and engine results in the audit directory."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from scitrace.schemas.findings import EngineResult, Finding

TSV_COLUMNS = [
    "finding_id",
    "module",
    "detector",
    "status",
    "code",
    "severity",
    "confidence",
    "verification",
    "title",
    "locations",
    "description",
    "alternative_explanations",
    "recommended_action",
    "quantitative_evidence",
    "engine_result_ids",
]


def location_str(loc) -> str:
    parts = [p for p in (loc.file, loc.sheet, loc.range, loc.fig_id, loc.panel, loc.image_id) if p]
    if loc.ref_index is not None:
        parts.append(f"ref{loc.ref_index}")
    if loc.page is not None:
        parts.append(f"p{loc.page}")
    return "!".join(parts)


def write_findings(findings: list[Finding], audit_dir: Path | str) -> tuple[Path, Path]:
    audit = Path(audit_dir)
    audit.mkdir(parents=True, exist_ok=True)
    json_path = audit / "findings.json"
    json_path.write_text(json.dumps([f.model_dump(mode="json") for f in findings], indent=2))
    tsv_path = audit / "findings.tsv"
    with tsv_path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=TSV_COLUMNS, delimiter="\t", quoting=csv.QUOTE_MINIMAL)
        w.writeheader()
        for f in findings:
            w.writerow(
                {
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
                    "description": f.description.replace("\n", " "),
                    "alternative_explanations": " | ".join(f.alternative_explanations),
                    "recommended_action": f.recommended_action,
                    "quantitative_evidence": json.dumps(
                        [q.values for q in f.quantitative_evidence], default=str
                    ),
                    "engine_result_ids": ",".join(f.engine_result_ids),
                }
            )
    return json_path, tsv_path


def read_findings(audit_dir: Path | str) -> list[Finding]:
    data = json.loads((Path(audit_dir) / "findings.json").read_text())
    return [Finding.model_validate(d) for d in data]


def write_engine_result(result: EngineResult, audit_dir: Path | str) -> Path:
    out = Path(audit_dir) / "engine_results"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{result.result_id}.json"
    path.write_text(result.model_dump_json(indent=2))
    return path
