"""CIT stage: resolve every reference of the parsed manuscript and emit identity findings.

Template findings only. Severity and confidence follow the design doc (4.6): a reference nobody
indexes is C5 at moderate severity; a wrong year or author is a mismatch; a retracted source is
major whatever claim it supports.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scitrace.config import Settings
from scitrace.engines import citations as cit
from scitrace.engines.base import make_result, timed
from scitrace.engines.scholarly import Route, make_http_routes
from scitrace.schemas.document import Document
from scitrace.schemas.findings import EngineResult, Finding, Location, QuantitativeEvidence
from scitrace.schemas.manifest import Manifest

NOT_INDEXED = (
    "Books, theses, preprints, datasets, software and web pages are often absent from "
    "Crossref, OpenAlex, PubMed and Europe PMC; a parsing error may also have truncated the title."
)
SERVICES = "Crossref, OpenAlex, PubMed or Europe PMC"


class _Ids:
    def __init__(self, module: str) -> None:
        self.module, self.n = module, 0

    def next(self) -> str:
        self.n += 1
        return f"{self.module}-{self.n:03d}"


def _load_document(audit: Path, manifest: Manifest) -> Document | None:
    path = audit / "parsed" / "document.json"
    if path.exists():
        return Document.model_validate_json(path.read_text())
    if manifest.by_kind("manuscript"):
        try:
            from scitrace.ingest.manuscript import parse_bundle_manuscript

            return parse_bundle_manuscript(audit, manifest)
        except Exception:  # noqa: BLE001
            return None
    return None


def _confidence(n_routes: int) -> str:
    return "high" if n_routes >= 2 else ("moderate" if n_routes == 1 else "low")


def _ev(rid: str, **values: Any) -> QuantitativeEvidence:
    clean = {
        k: (v if isinstance(v, int | float | str) or v is None else str(v))
        for k, v in values.items()
    }
    return QuantitativeEvidence(values=clean, engine_result_id=rid)


def _work_line(work: dict[str, Any] | None) -> str:
    if not work:
        return "no record"
    first = (work.get("authors") or [""])[0]
    bits = [b for b in (first, str(work.get("year") or ""), work.get("title") or "") if b]
    venue = work.get("journal_abbrev") or work.get("journal")
    tail = ", ".join(b for b in (venue, work.get("volume")) if b)
    line = ", ".join(bits)
    if tail:
        line += f" ({tail})"
    if work.get("doi"):
        line += f" doi:{work['doi']}"
    return line


def _notice_lines(notices: list[dict[str, Any]], kinds: set[str]) -> str:
    parts: list[str] = []
    for n in notices:
        if n["type"] in kinds:
            ident = n.get("doi") or n.get("pmid") or ""
            line = f"{n['type'].replace('_', ' ')} {ident} {n.get('date') or ''}".strip()
            if line not in parts:
                parts.append(line)
    return "; ".join(parts)


def _field(d: dict[str, Any] | None, key: str) -> Any:
    d = d or {}
    val = d.get(key)
    if key == "authors":
        return (val or [""])[0]
    return val


def _mismatch_parts(r: cit.Resolution) -> list[str]:
    names = {
        "first_author": ("first author", "authors"),
        "year": ("year", "year"),
        "volume": ("volume", "volume"),
        "pages": ("pages", "pages"),
        "journal": ("journal", "journal"),
    }
    parts = []
    for key in r.mismatches:
        label, attr = names[key]
        parts.append(f"{label} '{_field(r.parsed, attr)}' versus '{_field(r.work, attr)}'")
    return parts


def _finding(ids: _Ids, rid: str, loc: Location, **kw: Any) -> Finding:
    kw.setdefault("code", "none")
    kw.setdefault("locations", [loc])
    kw.setdefault("engine_result_ids", [rid])
    return Finding(finding_id=ids.next(), module="CIT", **kw)


def _one(r: cit.Resolution, rid: str, ids: _Ids, loc: Location, thr: float) -> list[Finding]:
    out: list[Finding] = []
    n_routes = len(r.routes_agreeing)
    searched = sorted(set(r.routes_queried) - set(r.routes_failed))
    if r.status == "unparsed":
        return [
            _finding(
                ids,
                rid,
                loc,
                detector="reference_unparsed",
                status="unassessable",
                code="C6",
                severity="informational",
                confidence="low",
                title=f"Reference {r.index} could not be parsed",
                description=f"No DOI, PMID or title was recovered from: {r.raw[:200]}",
                recommended_action="Check the reference string by hand.",
            )
        ]
    if r.status == "unavailable":
        return [
            _finding(
                ids,
                rid,
                loc,
                detector="reference_unavailable",
                status="unassessable",
                code="C6",
                severity="informational",
                confidence="low",
                title=f"Reference {r.index}: no bibliographic service could be reached",
                description=f"Routes failed: {', '.join(r.routes_failed)}. {r.note or ''}".strip(),
                recommended_action="Re-run with network access, or without --offline.",
            )
        ]
    if r.status == "not_found":
        best = r.candidates[0] if r.candidates else None
        if best:
            closest = f" Closest candidate scored {best['score']:.2f}: {best['title']}"
            closest += f" ({best['year']})."
        else:
            closest = " No candidate was returned."
        partial = bool(r.routes_failed)  # a service was down: review, not a verdict
        return [
            _finding(
                ids,
                rid,
                loc,
                detector="reference_not_found",
                status="review" if partial else "discrepancy",
                code="C5",
                severity="moderate",
                confidence="low" if partial else ("high" if len(searched) >= 3 else "moderate"),
                title=f"Reference {r.index} was not found in any bibliographic index",
                description=(
                    f"Searched {len(searched)} service(s) ({', '.join(searched)}) for: "
                    f"{r.raw[:300]}{closest}"
                    + (f" Not reached: {', '.join(r.routes_failed)}." if partial else "")
                ),
                quantitative_evidence=[
                    _ev(
                        rid,
                        routes_searched=len(searched),
                        best_candidate_score=best["score"] if best else 0.0,
                    )
                ],
                alternative_explanations=[NOT_INDEXED],
                recommended_action="Ask the authors for the DOI or a copy of the cited work.",
            )
        ]
    if r.status == "doi_mismatch":
        if r.doi_problem == "not_resolving":
            desc = f"DOI {r.doi_given} is not registered at {SERVICES}."
            title = f"Reference {r.index}: DOI does not resolve"
        else:
            desc = f"DOI {r.doi_given} belongs to a different work: {_work_line(r.doi_work)}."
            title = f"Reference {r.index}: DOI points at a different work"
        if r.work:
            desc += f" The reference text matches {_work_line(r.work)} (score {r.score:.2f})."
        else:
            desc += " No work matching the reference text was found either."
        out.append(
            _finding(
                ids,
                rid,
                loc,
                detector="doi_mismatch",
                status="discrepancy",
                code="C5",
                severity="moderate",
                confidence="high",
                title=title,
                description=desc,
                quantitative_evidence=[
                    _ev(
                        rid,
                        doi_given=r.doi_given,
                        doi_of_matching_work=(r.work or {}).get("doi"),
                        text_match_score=r.score,
                    )
                ],
                alternative_explanations=[
                    "A typographical error in the DOI; the publisher may have re-registered it."
                ],
                recommended_action="Correct the DOI to the work the text describes.",
            )
        )
    elif r.status == "mismatch":
        m = r.match or {}
        out.append(
            _finding(
                ids,
                rid,
                loc,
                detector="reference_mismatch",
                status="discrepancy",
                severity="moderate" if "first_author" in r.mismatches else "minor",
                confidence=_confidence(n_routes),
                title=f"Reference {r.index}: {', '.join(r.mismatches)} differ from the index",
                description=(
                    f"The title matches {_work_line(r.work)} (title similarity "
                    f"{m.get('title') or 0:.2f}, {n_routes} route(s) agree) but "
                    f"{'; '.join(_mismatch_parts(r))}."
                ),
                quantitative_evidence=[
                    _ev(
                        rid,
                        match_score=r.score,
                        title_similarity=m.get("title"),
                        year_diff=m.get("year_diff"),
                        routes_agreeing=n_routes,
                    )
                ],
                alternative_explanations=[
                    "Online-first versus print metadata; the index may hold the error."
                ],
                recommended_action="Compare the reference with the publisher's record.",
            )
        )
    elif r.status == "ambiguous":
        fields = ", ".join(r.mismatches) or "title wording"
        out.append(
            _finding(
                ids,
                rid,
                loc,
                detector="reference_ambiguous",
                status="review",
                severity="minor",
                confidence="low",
                title=f"Reference {r.index} resolved only partially",
                description=(
                    f"Best candidate {_work_line(r.work)} scored {r.score:.2f} against the "
                    f"reference text (threshold {thr:.2f}); differing fields: {fields}."
                ),
                quantitative_evidence=[
                    _ev(rid, match_score=r.score, title_similarity=(r.match or {}).get("title"))
                ],
                alternative_explanations=[
                    NOT_INDEXED,
                    "The reference may cite a different edition or a preprint.",
                ],
                recommended_action="Confirm the intended work by hand.",
            )
        )
    if r.retracted:
        notes = _notice_lines(r.notices, {"retraction"})
        out.append(
            _finding(
                ids,
                rid,
                loc,
                detector="retraction_status",
                status="discrepancy",
                severity="major",
                confidence="high" if len(r.retraction_sources) >= 2 else "moderate",
                title=f"Reference {r.index} cites a retracted article",
                description=(
                    f"{_work_line(r.work)} is marked retracted by "
                    f"{', '.join(r.retraction_sources)}." + (f" Notices: {notes}." if notes else "")
                ),
                quantitative_evidence=[_ev(rid, retraction_sources=len(r.retraction_sources))],
                alternative_explanations=[
                    "The manuscript may cite the work as an example of a retracted study."
                ],
                recommended_action=(
                    "Check how the manuscript uses this source; a retracted source cannot "
                    "support a claim."
                ),
            )
        )
        return out
    kinds = {n["type"] for n in r.notices if n["type"] in ("correction", "expression_of_concern")}
    if kinds:
        eoc = "expression_of_concern" in kinds
        label = " and ".join(k.replace("_", " ") for k in sorted(kinds))
        out.append(
            _finding(
                ids,
                rid,
                loc,
                detector="correction_notice",
                status="review",
                severity="moderate" if eoc else "minor",
                confidence="moderate",
                title=f"Reference {r.index} has {label} notice(s)",
                description=f"{_work_line(r.work)}: {_notice_lines(r.notices, kinds)}",
                alternative_explanations=["The correction may not touch the cited result."],
                recommended_action="Read the notice and check whether the cited result changed.",
            )
        )
    return out


def citation_findings(
    out: cit.CitationsOutput, rid: str, ids: _Ids, doc_file: str, thr: float = 0.85
) -> list[Finding]:
    findings: list[Finding] = []
    n_ok = n_two = 0
    for r in out.resolutions:
        loc = Location(file=doc_file, ref_index=r.index, section="references")
        if r.status in ("resolved", "mismatch"):
            n_ok += 1
            n_two += len(r.routes_agreeing) >= 2
        findings.extend(_one(r, rid, ids, loc, thr))
    findings.append(
        _finding(
            ids,
            rid,
            Location(file=doc_file, section="references"),
            detector="reference_identity",
            status="consistent",
            severity="informational",
            confidence="high",
            title=(
                f"{n_ok} of {out.n_references} references resolved to indexed works; "
                f"{n_two} on two or more services"
            ),
            description=(
                f"Services: {', '.join(out.routes)}. Status counts: "
                f"{json.dumps(out.counts, sort_keys=True)}."
            ),
            quantitative_evidence=[
                _ev(rid, n_references=out.n_references, n_resolved=n_ok, n_two_routes=n_two)
            ],
        )
    )
    return findings


def enrich_document(document: Document, out: cit.CitationsOutput) -> None:
    by_index = {r.index: r for r in out.resolutions}
    for ref in document.references:
        r = by_index.get(ref.index)
        if r and r.work and r.status in ("resolved", "mismatch"):
            ref.doi = ref.doi or r.work.get("doi")
            ref.pmid = ref.pmid or r.work.get("pmid")
            ref.openalex_id = ref.openalex_id or r.work.get("openalex_id")


def run_citation_audit(
    audit_dir: Path | str, settings: Settings, routes: list[Route] | None = None
) -> tuple[list[Finding], EngineResult | None, cit.CitationsOutput | None]:
    audit = Path(audit_dir)
    manifest = Manifest.model_validate_json((audit / "manifest.json").read_text())
    ids = _Ids("CIT")
    document = _load_document(audit, manifest)
    doc_file = Path(document.source_path).name if document else "manuscript"
    if document is None or not document.references:
        reason = "No manuscript in the bundle" if document is None else "No reference list parsed"
        finding = Finding(
            finding_id=ids.next(),
            module="CIT",
            detector="coverage",
            status="unassessable",
            code="C6",
            severity="informational",
            confidence="low",
            title="Citations not assessed",
            description=reason + ".",
            locations=[Location(file=doc_file)],
            recommended_action="Add the manuscript (PDF, JATS XML or DOCX) to the bundle.",
        )
        return [finding], None, None
    cfg = settings.citations
    routes = routes if routes is not None else make_http_routes(cfg)
    with timed() as t:
        out = cit.run_citations(document.references, routes, cfg)
    result = make_result(
        cit.ENGINE,
        cit.VERSION,
        {**cfg.model_dump(), "routes": [r.name for r in routes]},
        [Location(file=doc_file, section="references")],
        out.to_dict(),
        n_comparisons_tested=sum(len(r.candidates) for r in out.resolutions),
        runtime_s=t["runtime_s"],
    )
    findings = citation_findings(out, result.result_id, ids, doc_file, cfg.metadata_match_threshold)
    enrich_document(document, out)
    parsed_dir = audit / "parsed"
    parsed_dir.mkdir(exist_ok=True)
    (parsed_dir / "document.json").write_text(document.model_dump_json(indent=2))
    (parsed_dir / "references_resolved.json").write_text(json.dumps(out.to_dict(), indent=2))
    return findings, result, out
