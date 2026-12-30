"""Claim-support stage (M4b): for every citation context, split into claims, fetch the cited
work's text, judge, verify quotes, and emit findings with C codes.

Needs the LLM gateway. Without it (``--no-llm`` or unreachable) every context is one
aggregated C6 finding, as the design requires. Numbers in findings are counts made here.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from scitrace.config import Settings
from scitrace.engines.base import make_result, timed
from scitrace.engines.scholarly import Http, load_scholarly_env
from scitrace.engines.sources import SourceText, fetch_source, select_passages
from scitrace.schemas.document import CitationContext, Document
from scitrace.schemas.findings import EngineResult, Finding, Location, QuantitativeEvidence
from scitrace.schemas.manifest import Manifest

ENGINE = "claims"
VERSION = "0.1.0"
RESOLVED = ("resolved", "mismatch")


class _Ids:
    def __init__(self, module: str, start: int = 0) -> None:
        self.module, self.n = module, start

    def next(self) -> str:
        self.n += 1
        return f"{self.module}-{self.n:03d}"


@dataclass
class ClaimRecord:
    context_id: str
    section: str
    sentence: str
    claim: str
    kind: str
    ref_index: int
    work: str
    source_kind: str
    source_origin: str
    llm_code: str | None
    final_code: str
    reason: str | None
    quote: str | None
    quote_ok: bool | None
    passage_id: str | None
    direct: bool | None
    scope_notes: list[str] = field(default_factory=list)
    rationale: str = ""
    confidence: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ClaimsOutput:
    records: list[ClaimRecord]
    n_contexts: int
    n_claims: int
    counts: dict[str, int]
    reasons: dict[str, int]
    sources: dict[str, dict[str, Any]]
    llm_calls: int
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "n_contexts": self.n_contexts,
            "n_claims": self.n_claims,
            "counts": self.counts,
            "reasons": self.reasons,
            "llm_calls": self.llm_calls,
            "sources": self.sources,
            "notes": self.notes,
            "records": [r.to_dict() for r in self.records],
        }


def _work_label(work: dict[str, Any]) -> str:
    first = (work.get("authors") or [""])[0]
    return ", ".join(
        str(x) for x in (first, work.get("year"), work.get("title"), work.get("journal")) if x
    )


def _unassessable(ids: _Ids, title: str, description: str, doc_file: str, n: int) -> Finding:
    return Finding(
        finding_id=ids.next(),
        module="CIT",
        detector="claim_support",
        status="unassessable",
        code="C6",
        severity="informational",
        confidence="low",
        title=title,
        description=description,
        locations=[Location(file=doc_file)],
        quantitative_evidence=[],
        recommended_action="Run with the LLM gateway available to judge claim support.",
    )


def run_claim_audit(
    audit_dir: Path | str,
    settings: Settings,
    *,
    client: Any | None = None,
    http: Http | None = None,
    id_start: int = 0,
) -> tuple[list[Finding], EngineResult | None, ClaimsOutput | None]:
    audit = Path(audit_dir)
    manifest = Manifest.model_validate_json((audit / "manifest.json").read_text())
    ids = _Ids("CIT", id_start)
    doc_path = audit / "parsed" / "document.json"
    resolved_path = audit / "parsed" / "references_resolved.json"
    doc_file = "manuscript"
    if not doc_path.exists():
        return (
            [
                _unassessable(
                    ids, "Claim support not assessed", "No parsed manuscript.", doc_file, 0
                )
            ],
            None,
            None,
        )
    document = Document.model_validate_json(doc_path.read_text())
    doc_file = Path(document.source_path).name
    contexts = list(document.citations)
    if not contexts:
        return (
            [
                _unassessable(
                    ids,
                    "Claim support not assessed",
                    "No citation contexts were found in the manuscript.",
                    doc_file,
                    0,
                )
            ],
            None,
            None,
        )
    if not resolved_path.exists():
        return (
            [
                _unassessable(
                    ids,
                    "Claim support not assessed",
                    "Reference identity has not been resolved; run the citation stage first.",
                    doc_file,
                    len(contexts),
                )
            ],
            None,
            None,
        )
    cfg = settings.claims
    if cfg.max_contexts:
        contexts = contexts[: cfg.max_contexts]
    if client is None:
        if not settings.llm.enabled:
            f = _unassessable(
                ids,
                f"{len(contexts)} citation contexts not assessed: LLM disabled",
                "Claim support needs the LLM judge; the run was made with --no-llm.",
                doc_file,
                len(contexts),
            )
            return [f], None, None
        from scitrace.llm import GatewayConfig, LLMClient, LLMUnavailable

        try:
            gateway = GatewayConfig.from_env(settings.llm.env_file)
            client = LLMClient(gateway, settings.llm, log_path=audit / "llm_calls.jsonl")
        except LLMUnavailable as exc:
            f = _unassessable(
                ids,
                f"{len(contexts)} citation contexts not assessed: LLM unavailable",
                str(exc),
                doc_file,
                len(contexts),
            )
            return [f], None, None
    _ = manifest
    resolved = json.loads(resolved_path.read_text())
    works = {
        r["index"]: r["work"]
        for r in resolved["resolutions"]
        if r.get("work") and r["status"] in RESOLVED
    }
    unresolved = {r["index"] for r in resolved["resolutions"] if r["index"] not in works}
    env = load_scholarly_env(settings.citations.env_file)
    http = http or Http(
        settings.citations.cache_dir,
        {"www.ebi.ac.uk": settings.citations.europepmc_rps, "api.unpaywall.org": 5},
        offline=settings.citations.offline,
        timeout_s=cfg.source_timeout_s,
    )
    from scitrace.agents import claims as agent

    with timed() as t:
        out = _run(contexts, works, unresolved, client, http, cfg, settings, env, agent)
    ev_dir = audit / "citation_evidence"
    ev_dir.mkdir(exist_ok=True)
    (ev_dir / "claims.json").write_text(json.dumps(out.to_dict(), indent=2))
    result = make_result(
        ENGINE,
        VERSION,
        {**cfg.model_dump(), "effort_judge": settings.llm.effort_judge},
        [Location(file=doc_file)],
        {k: v for k, v in out.to_dict().items() if k != "records"},
        n_comparisons_tested=out.n_claims,
        runtime_s=t["runtime_s"],
    )
    findings = claim_findings(out, result.result_id, ids, doc_file)
    return findings, result, out


def _run(contexts, works, unresolved, client, http, cfg, settings, env, agent) -> ClaimsOutput:
    notes: list[str] = []
    llm_calls = 0
    split = agent.split_contexts(
        client, contexts, effort=settings.llm.effort_mapper, batch_size=cfg.batch_size
    )
    llm_calls += -(-len(contexts) // cfg.batch_size)
    needed = sorted(
        {r for c in contexts for cl in split[c.id] for r in cl.ref_indices if r in works}
    )
    sources: dict[int, SourceText] = {}

    def get_source(idx: int) -> tuple[int, SourceText]:
        return idx, fetch_source(
            works[idx], http, full_text=cfg.full_text, unpaywall_email=env.get("UNPAYWALL_EMAIL")
        )

    with ThreadPoolExecutor(max_workers=cfg.max_workers) as pool:
        for idx, src in pool.map(get_source, needed):
            sources[idx] = src
    by_ctx = {c.id: c for c in contexts}
    jobs: list[tuple[CitationContext, Any, int]] = []
    records: list[ClaimRecord] = []
    for c in contexts:
        for cl in split[c.id]:
            for r in cl.ref_indices:
                if r in works:
                    jobs.append((c, cl, r))
                else:
                    records.append(
                        ClaimRecord(
                            c.id,
                            c.section_id,
                            c.sentence,
                            cl.text,
                            cl.kind,
                            r,
                            "",
                            "none",
                            "none",
                            None,
                            "C6",
                            "reference_unresolved" if r in unresolved else "reference_unknown",
                            None,
                            None,
                            None,
                            None,
                            [],
                            "",
                            None,
                        )
                    )

    def judge(job: tuple[CitationContext, Any, int]) -> ClaimRecord:
        c, cl, r = job
        src = sources[r]
        label = _work_label(works[r])
        if src.kind == "none":
            return ClaimRecord(
                c.id,
                c.section_id,
                c.sentence,
                cl.text,
                cl.kind,
                r,
                label,
                "none",
                src.origin,
                None,
                "C6",
                "no_source_text",
                None,
                None,
                None,
                None,
                [],
                "; ".join(src.notes),
                None,
            )
        passages = select_passages(
            src, f"{cl.text} {c.sentence}", cfg.max_passages, cfg.passage_chars
        )
        try:
            j, post = agent.judge_claim(
                client, cl, c.sentence, label, src, passages, effort=settings.llm.effort_judge
            )
        except Exception as exc:  # noqa: BLE001 - one failed call must not stop the stage
            return ClaimRecord(
                c.id,
                c.section_id,
                c.sentence,
                cl.text,
                cl.kind,
                r,
                label,
                src.kind,
                src.origin,
                None,
                "C6",
                "llm_error",
                None,
                None,
                None,
                None,
                [],
                f"{type(exc).__name__}: {str(exc)[:200]}",
                None,
            )
        return ClaimRecord(
            c.id,
            c.section_id,
            c.sentence,
            cl.text,
            cl.kind,
            r,
            label,
            src.kind,
            src.origin,
            post["llm_code"],
            post["final_code"],
            post["reason"],
            j.quote,
            post["quote_ok"],
            j.passage_id,
            j.direct,
            list(j.scope_notes),
            j.rationale,
            j.confidence,
        )

    with ThreadPoolExecutor(max_workers=cfg.max_workers) as pool:
        judged = list(pool.map(judge, jobs))
    llm_calls += sum(1 for r in judged if r.llm_code is not None)
    records.extend(judged)
    records.sort(key=lambda r: (r.context_id, r.ref_index))
    counts: dict[str, int] = {}
    reasons: dict[str, int] = {}
    for r in records:
        counts[r.final_code] = counts.get(r.final_code, 0) + 1
        if r.reason:
            reasons[r.reason] = reasons.get(r.reason, 0) + 1
    _ = by_ctx
    return ClaimsOutput(
        records,
        len(contexts),
        len(records),
        counts,
        reasons,
        {str(k): v.to_dict() for k, v in sources.items()},
        llm_calls,
        notes,
    )


SEVERITY = {"C4": "major", "C3": "moderate", "C2": "minor"}
STATUS = {"C4": "discrepancy", "C3": "discrepancy", "C2": "review"}
DETECTOR = {"C4": "claim_contradicted", "C3": "claim_unsupported", "C2": "claim_partial"}
REASON_TEXT = {
    "no_source_text": "no abstract or full text could be obtained for the cited work",
    "abstract_only_unsupported": "only the abstract was available; it does not address the claim",
    "quote_unverified": "the judge's quotation could not be found verbatim in the source text",
    "reference_unresolved": "the cited reference was not resolved to an indexed work",
    "reference_unknown": "the cited reference number has no entry in the reference list",
    "llm_error": "the LLM call failed",
}


def _ev(rid: str, **values: Any) -> QuantitativeEvidence:
    return QuantitativeEvidence(values=values, engine_result_id=rid)


def claim_findings(out: ClaimsOutput, rid: str, ids: _Ids, doc_file: str) -> list[Finding]:
    findings: list[Finding] = []
    for r in out.records:
        if r.final_code not in ("C2", "C3", "C4"):
            continue
        loc = Location(file=doc_file, ref_index=r.ref_index, section=r.section)
        quote = f' Source passage ({r.passage_id or "abstract"}): "{r.quote}"' if r.quote else ""
        scope = f" Scope: {', '.join(r.scope_notes)}." if r.scope_notes else ""
        extent = "full text" if r.source_kind == "full_text" else "abstract"
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="CIT",
                detector=DETECTOR[r.final_code],
                status=STATUS[r.final_code],
                code=r.final_code,
                severity=SEVERITY[r.final_code],
                confidence="moderate" if r.confidence == "high" else "low",
                title=f"Reference {r.ref_index}: claim {r.final_code.lower()} "
                f"({DETECTOR[r.final_code].split('_')[1]}) in {r.section}",
                description=(
                    f'Claim: "{r.claim}" (from: {r.sentence}) cited to {r.work}. '
                    f"Judged from the {extent}: {r.rationale}{quote}{scope}"
                ),
                locations=[loc],
                quantitative_evidence=[
                    _ev(rid, source_kind=r.source_kind, quote_verified=r.quote_ok)
                ],
                alternative_explanations=[
                    "The claim may be supported by another reference cited in the same sentence.",
                    "The passage selection may have missed the relevant part of a long full text.",
                ],
                recommended_action="Read the cited work at the quoted passage and decide whether "
                "the sentence should be reworded or the citation changed.",
                engine_result_ids=[rid],
                evidence_artifacts=["citation_evidence/claims.json"],
            )
        )
    scoped = [
        r for r in out.records if r.final_code == "C1" and r.scope_notes and r.kind != "method"
    ]
    for r in scoped:
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="CIT",
                detector="claim_scope",
                status="review",
                code="C1",
                severity="minor",
                confidence="low",
                title=f"Reference {r.ref_index}: supported with a change of scope "
                f"({', '.join(r.scope_notes)})",
                description=f'Claim: "{r.claim}" cited to {r.work}. {r.rationale}'
                + (f' Source passage: "{r.quote}"' if r.quote else ""),
                locations=[Location(file=doc_file, ref_index=r.ref_index, section=r.section)],
                quantitative_evidence=[_ev(rid, source_kind=r.source_kind)],
                alternative_explanations=["The manuscript may make the scope explicit elsewhere."],
                recommended_action="Check that the sentence does not overstate the cited result.",
                engine_result_ids=[rid],
                evidence_artifacts=["citation_evidence/claims.json"],
            )
        )
    for reason, n in sorted(out.reasons.items()):
        if reason in ("abstract_only_cap",):
            continue
        refs = sorted({r.ref_index for r in out.records if r.reason == reason})
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="CIT",
                detector="claim_support",
                status="unassessable",
                code="C6",
                severity="informational",
                confidence="low",
                title=f"{n} claim(s) could not be assessed: {reason.replace('_', ' ')}",
                description=f"{REASON_TEXT.get(reason, reason)}. References: "
                f"{', '.join(map(str, refs[:40]))}{' ...' if len(refs) > 40 else ''}.",
                locations=[Location(file=doc_file, ref_index=r) for r in refs[:20]],
                quantitative_evidence=[_ev(rid, n_claims=n)],
                engine_result_ids=[rid],
            )
        )
    n_sup = out.counts.get("C0", 0) + out.counts.get("C1", 0)
    findings.append(
        Finding(
            finding_id=ids.next(),
            module="CIT",
            detector="claim_support",
            status="consistent",
            code="none",
            severity="informational",
            confidence="moderate",
            title=f"{n_sup} of {out.n_claims} claim-reference pairs supported (C0/C1) across "
            f"{out.n_contexts} citation contexts",
            description=f"Code counts: {json.dumps(out.counts, sort_keys=True)}; "
            f"sources: {sum(1 for s in out.sources.values() if s['kind'] == 'full_text')} full "
            f"texts, {sum(1 for s in out.sources.values() if s['kind'] == 'abstract')} abstracts; "
            f"{out.llm_calls} LLM calls.",
            locations=[Location(file=doc_file)],
            quantitative_evidence=[
                _ev(rid, n_claims=out.n_claims, n_supported=n_sup, llm_calls=out.llm_calls)
            ],
            engine_result_ids=[rid],
            evidence_artifacts=["citation_evidence/claims.json"],
        )
    )
    return findings
