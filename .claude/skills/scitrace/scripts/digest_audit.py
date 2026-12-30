#!/usr/bin/env python3
"""Compact digest of a SciTRACE audit directory, for reading before answering a person.

    python3 digest_audit.py <audit>                 coverage, stages, counts, top findings
    python3 digest_audit.py <audit> --finding ID    one finding in full (evidence, prose, verifier record)
    python3 digest_audit.py <audit> --status review --module DATA --limit 30
    python3 digest_audit.py <audit> --json          machine-readable digest

Deterministic: it only reads findings.json, audit_summary.json and manifest.json and
prints what is there. It computes nothing new.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

SEV = {"critical": 0, "major": 1, "moderate": 2, "minor": 3, "informational": 4}
STATUS_ORDER = {"discrepancy": 0, "review": 1, "unassessable": 2, "consistent": 3}


def load(audit: Path):
    fj = audit / "findings.json"
    if not fj.exists():
        sys.exit(
            f"{audit} has no findings.json (not an audit directory, or the run has not finished)"
        )
    raw = json.loads(fj.read_text())
    findings = raw["findings"] if isinstance(raw, dict) and "findings" in raw else raw
    summary = (
        json.loads((audit / "audit_summary.json").read_text())
        if (audit / "audit_summary.json").exists()
        else {}
    )
    manifest = (
        json.loads((audit / "manifest.json").read_text())
        if (audit / "manifest.json").exists()
        else {}
    )
    panels = {}
    pj = audit / "parsed" / "panels.json"
    if pj.exists():
        try:
            p = json.loads(pj.read_text())
            panels = {"figure_images": len(p.get("images", [])), "panels": len(p.get("panels", []))}
        except Exception:  # noqa: BLE001
            panels = {}
    doc = {}
    dj = audit / "parsed" / "document.json"
    if dj.exists():
        try:
            d = json.loads(dj.read_text())
            doc = {
                "format": d.get("format"),
                "captions": len(d.get("captions", [])),
                "references": len(d.get("references", [])),
                "citation_contexts": len(d.get("citations", [])),
            }
        except Exception:  # noqa: BLE001
            doc = {}
    return findings, summary, manifest | {"_panels": panels, "_doc": doc}


def loc_str(f) -> str:
    out = []
    for loc in f.get("locations", [])[:3]:
        if isinstance(loc, dict):
            parts = []
            if loc.get("file"):
                name = str(loc["file"]).rsplit("/", 1)[-1]
                parts.append(name if len(name) <= 24 else name[:10] + ".." + name[-11:])
            parts += [
                str(loc.get(k))
                for k in ("sheet", "range", "fig_id", "panel", "image_id")
                if loc.get(k)
            ]
            if loc.get("ref_index") is not None:
                parts.append(f"ref{loc['ref_index']}")
            if loc.get("page") is not None:
                parts.append(f"p{loc['page']}")
            out.append("!".join(parts) if parts else json.dumps(loc)[:60])
        else:
            out.append(str(loc))
    return "; ".join(out)


def one_finding(f) -> str:
    lines = [
        f"{f['finding_id']}  {f['module']}/{f.get('detector') or '-'}  status={f['status']}  "
        f"severity={f['severity']}  confidence={f['confidence']}  verification={f.get('verification', 'unverified')}  code={f.get('code', 'none')}",
        f"title: {f['title']}",
        f"locations: {loc_str(f) or '-'}",
    ]
    if f.get("quantitative_evidence"):
        lines.append("quantitative evidence:")
        for q in f["quantitative_evidence"]:
            lines.append("  " + json.dumps(q, ensure_ascii=False))
    if f.get("description"):
        lines.append(f"description: {f['description']}")
    for alt in f.get("alternative_explanations", []):
        lines.append(f"alternative: {alt}")
    if f.get("recommended_action"):
        lines.append(f"recommended action: {f['recommended_action']}")
    if f.get("evidence_artifacts"):
        lines.append("artifacts: " + ", ".join(f["evidence_artifacts"]))
    if f.get("engine_result_ids"):
        lines.append("engine results: " + ", ".join(f["engine_result_ids"]))
    if f.get("llm_review"):
        lines.append("llm_review:")
        lines.append(
            "  " + json.dumps(f["llm_review"], ensure_ascii=False, indent=2).replace("\n", "\n  ")
        )
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("audit", type=Path)
    ap.add_argument("--finding", help="print one finding in full")
    ap.add_argument(
        "--reference",
        type=int,
        help="print one reference's resolution record (parsed/references_resolved.json)",
    )
    ap.add_argument("--status", choices=["discrepancy", "review", "unassessable", "consistent"])
    ap.add_argument("--module", choices=["DATA", "RNG", "IMG", "CIT", "MAP"])
    ap.add_argument("--limit", type=int, default=25)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.reference is not None:
        rr = a.audit / "parsed" / "references_resolved.json"
        if not rr.exists():
            sys.exit(f"{rr} not found; run `scitrace cite` first")
        data = json.loads(rr.read_text())
        hits = [r for r in data.get("resolutions", []) if r.get("index") == a.reference]
        if not hits:
            sys.exit(f"no reference {a.reference} in {rr}")
        r = hits[0]
        print(
            f"reference {r['index']}  status={r['status']}  score={r.get('score')}  retracted={r.get('retracted')}"
        )
        print(f"raw: {r.get('raw')}")
        w = r.get("work") or {}
        print(
            f"work: {w.get('title')} | {', '.join((w.get('authors') or [])[:3])} | {w.get('year')} | {w.get('journal')} {w.get('volume')}:{w.get('pages')} | doi {w.get('doi')} | pmid {w.get('pmid')} | pmcid {w.get('pmcid')}"
        )
        print(
            f"routes queried: {r.get('routes_queried')}  agreeing: {r.get('routes_agreeing')}  failed: {r.get('routes_failed')}"
        )
        print(f"match: {json.dumps(r.get('match'))}")
        if r.get("mismatches"):
            print(f"mismatches: {r['mismatches']}")
        if r.get("doi_problem"):
            print(
                f"doi problem: {r['doi_problem']}  given {r.get('doi_given')}  resolves to {r.get('doi_work')}"
            )
        if r.get("retracted"):
            print(f"retraction sources: {r.get('retraction_sources')}")
        for n in r.get("notices") or []:
            print("  notice: " + json.dumps(n, ensure_ascii=False))
        if r.get("note"):
            print(f"note: {r['note']}")
        return 0

    findings, summary, manifest = load(a.audit)

    if a.finding:
        hits = [f for f in findings if f["finding_id"] == a.finding]
        if not hits:
            sys.exit(f"no finding {a.finding} in {a.audit}")
        print(one_finding(hits[0]))
        return 0

    by_status = Counter(f["status"] for f in findings)
    reportable = [f for f in findings if f["status"] != "consistent"]
    by_sev = Counter(f["severity"] for f in reportable)
    by_module = Counter((f["module"], f["status"]) for f in findings)
    by_ver = Counter(f.get("verification", "unverified") for f in findings)
    cov = manifest.get("coverage", {})

    digest = {
        "audit": str(a.audit),
        "bundle_id": manifest.get("bundle_id"),
        "coverage": {
            "files": summary.get("n_files"),
            "blocks": summary.get("n_blocks"),
            "vectors": summary.get("n_vectors"),
            "workbooks": cov.get("workbooks"),
            "sheets": cov.get("sheets"),
            "csv": cov.get("csv_files"),
            "supplementary_images": cov.get("images"),
            "pdf_pages": cov.get("pdf_pages"),
            **manifest.get("_panels", {}),
            **manifest.get("_doc", {}),
        },
        "llm_stages": {
            "mapper_declarations": (summary.get("stages", {}).get("mapper") or {}).get(
                "declarations"
            ),
            "claim_judge": "ran"
            if (a.audit / "citation_evidence" / "claims.json").exists()
            else "not run",
            "interpreter": "skipped"
            if "skipped" in (summary.get("stages", {}).get("interpreter") or {})
            else ("ran" if summary.get("stages", {}).get("interpreter") else "no record"),
            "verifier": "skipped"
            if "skipped" in (summary.get("stages", {}).get("verifier") or {})
            else ("ran" if summary.get("stages", {}).get("verifier") else "no record"),
        },
        "stages": summary.get("stages", {}),
        "notes": summary.get("notes", []) + manifest.get("notes", []),
        "findings_total": len(findings),
        "by_status": dict(by_status),
        "reportable_by_severity": dict(by_sev),
        "by_verification": dict(by_ver),
        "by_module_status": {f"{m}/{s}": n for (m, s), n in sorted(by_module.items())},
        "report_files": {
            name: (a.audit / name).exists()
            for name in (
                "full_audit_report.html",
                "executive_summary.md",
                "audit_findings.xlsx",
                "findings.tsv",
            )
        },
    }

    sel = [f for f in findings if f["status"] != "consistent"]
    if a.status:
        sel = [f for f in findings if f["status"] == a.status]
    if a.module:
        sel = [f for f in sel if f["module"] == a.module]
    sel.sort(
        key=lambda f: (
            STATUS_ORDER.get(f["status"], 9),
            SEV.get(f["severity"], 9),
            0 if f.get("verification") == "confirmed_independent" else 1,
            f["finding_id"],
        )
    )
    top = sel[: a.limit]
    digest["top"] = [
        {
            k: f.get(k)
            for k in (
                "finding_id",
                "module",
                "detector",
                "status",
                "severity",
                "confidence",
                "verification",
                "code",
                "title",
            )
        }
        | {"locations": loc_str(f)}
        for f in top
    ]
    refuted = [f for f in findings if f.get("verification") == "refuted"]
    digest["refuted"] = [
        {
            "finding_id": f["finding_id"],
            "title": f["title"],
            "reason": ((f.get("llm_review") or {}).get("verifier") or {}).get("note"),
        }
        for f in refuted[: a.limit]
    ]
    unassessable = [f for f in findings if f["status"] == "unassessable"]
    digest["unassessable"] = [
        {"finding_id": f["finding_id"], "title": f["title"]} for f in unassessable[: a.limit]
    ]

    if a.json:
        print(json.dumps(digest, indent=1, ensure_ascii=False))
        return 0

    c = digest["coverage"]
    print(f"Audit {a.audit}  bundle {digest['bundle_id']}")
    print(
        f"coverage: files {c['files']} | workbooks {c['workbooks']} sheets {c['sheets']} csv {c['csv']} | "
        f"blocks {c['blocks']} vectors {c['vectors']} | figure images {c.get('figure_images')} in {c.get('panels')} panels "
        f"(supplementary image files {c['supplementary_images']}) | pdf pages {c['pdf_pages']}"
    )
    if c.get("format"):
        print(
            f"manuscript: {c['format']} | captions {c['captions']} | references {c['references']} | citation sentences {c['citation_contexts']}"
        )
    ls = digest["llm_stages"]
    print(
        f"llm stages: mapper declarations {ls['mapper_declarations']} | claim judge {ls['claim_judge']} | "
        f"interpreter {ls['interpreter']} | verifier {ls['verifier']}"
    )
    for name, info in digest["stages"].items():
        txt = json.dumps(info, ensure_ascii=False)
        print(f"stage {name}: {txt[:300]}{' ...' if len(txt) > 300 else ''}")
    if not digest["stages"]:
        print("stages: none recorded (deterministic run, or run not finished)")
    for n in digest["notes"]:
        print(f"note: {n}")
    print(
        f"findings {len(findings)}: "
        + ", ".join(
            f"{k} {v}"
            for k, v in sorted(by_status.items(), key=lambda kv: STATUS_ORDER.get(kv[0], 9))
        )
    )
    print("reportable by severity: " + ", ".join(f"{k} {by_sev.get(k, 0)}" for k in SEV))
    print("verification: " + ", ".join(f"{k} {v}" for k, v in by_ver.items()))
    print("by module: " + ", ".join(f"{k} {v}" for k, v in digest["by_module_status"].items()))
    print(
        "report files: "
        + ", ".join(f"{k} {'yes' if v else 'no'}" for k, v in digest["report_files"].items())
    )
    label = f"status={a.status}" if a.status else "reportable"
    print(
        f"\ntop {len(top)} of {len(sel)} {label}{' module=' + a.module if a.module else ''} (status, severity, verified first):"
    )
    for f in top:
        print(
            f"  {f['finding_id']:9s} {f['status']:12s} {f['severity']:13s} {f['confidence']:9s} "
            f"{(f.get('verification') or 'unverified'):21s} {f.get('code') or 'none':4s} {f['title'][:70]}  [{loc_str(f)[:90]}]"
        )
    if refuted:
        print(f"\nrefuted by the verifier ({len(refuted)}):")
        for r in digest["refuted"]:
            print(
                f"  {r['finding_id']:9s} {r['title'][:70]}"
                + (f"  -- {str(r['reason'])[:120]}" if r.get("reason") else "")
            )
    if unassessable:
        print(f"\nunassessable ({len(unassessable)}):")
        for u in digest["unassessable"]:
            print(f"  {u['finding_id']:9s} {u['title'][:90]}")
    print("\nuse --finding ID for one finding in full; executive_summary.md for the prose summary")
    return 0


if __name__ == "__main__":
    sys.exit(main())
