"""M5 stages without a gateway: evidence mapper (sheet links, verbatim guard, exclusion lists),
interpreter number guard, verifier verdict application through a fake tool loop, report build,
and the full pipeline on a synthetic bundle."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from scitrace.agents import interpreter as interp
from scitrace.agents import verifier as ver
from scitrace.agents.audit_tools import AuditTools
from scitrace.bench.generate import random_spec, write_bundle
from scitrace.bench.inject import inject
from scitrace.bench.references import registry_routes
from scitrace.config import load_settings
from scitrace.ingest.manifest import register_bundle
from scitrace.ingest.manuscript import parse_bundle_manuscript
from scitrace.mapping import mapper
from scitrace.pipeline import run_pipeline
from scitrace.report.build import build_report
from scitrace.schemas.document import Caption, Document, Section
from scitrace.schemas.evidence import EvidenceMap, EvidenceRow
from scitrace.schemas.findings import Finding, Location, QuantitativeEvidence


def _doc() -> Document:
    return Document(
        source_path="m.pdf",
        sections=[
            Section(
                id="methods",
                title="Methods",
                text="Fold change was calculated as the ratio of treated to control signal. Random numbers were generated with a fixed seed for the null model.",
            )
        ],
        captions=[
            Caption(
                fig_id="Fig2",
                text="Fig. 2 Growth. The same control group is shown in a and c. n = 5 mice per group.",
                panel_labels=["a", "b", "c"],
            )
        ],
    )


class FakeMapperClient:
    def complete_structured(self, *, stage, system, user, schema, effort="medium", max_tokens=None):
        return mapper.Declarations(
            rows=[
                mapper.Declaration(
                    kind="shared_control",
                    text="The same control group is shown in a and c",
                    fig_id="Fig2",
                ),
                mapper.Declaration(
                    kind="derived_var",
                    text="Fold change was calculated as the ratio of treated to control signal",
                ),
                mapper.Declaration(
                    kind="simulated_var", text="this sentence is not in the manuscript", fig_id=None
                ),
                mapper.Declaration(kind="sample_size", text="n = 5 mice per group", fig_id="Fig2"),
            ]
        )


def test_mapper_links_and_verbatim_guard() -> None:
    emap = mapper.build_evidence_map(
        _doc(),
        [("source_data/sd.xlsx", "Figure 2a"), ("source_data/sd.xlsx", "raw")],
        FakeMapperClient(),
    )
    kinds = [(r.kind, r.status) for r in emap.rows]
    assert ("caption_sheet", "confirmed") in kinds
    assert ("shared_control", "confirmed") in kinds and ("derived_var", "confirmed") in kinds
    assert ("simulated_var", "unresolved") in kinds  # invented span is kept but marked
    link = next(r for r in emap.rows if r.kind == "caption_sheet")
    assert link.fig_id == "Fig2" and link.panel == "a"


def _finding(fid: str, module: str, detector: str, **kw) -> Finding:
    base = dict(
        finding_id=fid,
        module=module,
        detector=detector,
        title=f"{detector} finding",
        status="discrepancy",
        severity="moderate",
        confidence="high",
        description="147 of 147 values match; max abs diff 0.0",
        locations=[
            Location(file="source_data/sd.xlsx", sheet="Figure 2a", range="B2:B20"),
            Location(file="source_data/sd.xlsx", sheet="Figure 2a", range="D2:D20"),
        ],
        quantitative_evidence=[
            QuantitativeEvidence(
                values={"n_matched": 147, "max_abs_diff": 0.0}, engine_result_id="r"
            )
        ],
        engine_result_ids=["r"],
    )
    base.update(kw)
    return Finding(**base)


def test_apply_evidence_map_uses_declarations_as_exclusions() -> None:
    emap = EvidenceMap(
        rows=[
            EvidenceRow(
                kind="caption_sheet",
                fig_id="Fig2",
                panel="a",
                file="source_data/sd.xlsx",
                sheet="Figure 2a",
                text="Figure 2a",
                status="confirmed",
            ),
            EvidenceRow(
                kind="shared_control", fig_id="Fig2", text="same control", status="confirmed"
            ),
            EvidenceRow(kind="derived_var", fig_id=None, text="fold change", status="confirmed"),
            EvidenceRow(kind="simulated_var", fig_id="Fig9", text="simulated", status="confirmed"),
        ]
    )
    seq = _finding("DATA-001", "DATA", "sequence")
    derived = _finding("DATA-002", "DATA", "derived")
    rng = _finding("RNG-001", "RNG", "rng_screen", status="review", severity="minor")
    other = _finding(
        "DATA-003",
        "DATA",
        "sequence",
        locations=[Location(file="x.xlsx", sheet="raw", range="A1:A9")],
    )
    log = mapper.apply_evidence_map([seq, derived, rng, other], emap)
    assert (
        seq.status == "review"
        and seq.severity == "minor"
        and "shared control" in seq.alternative_explanations[0].lower()
    )
    assert seq.locations[0].fig_id == "Fig2"
    assert derived.status == "consistent"
    assert rng.severity == "minor"  # simulation declared for Fig9 only, not Fig2
    assert other.status == "discrepancy"
    assert len(log) == 2


class FakeInterpClient:
    def __init__(self, text: str) -> None:
        self.text = text

    def complete_structured(self, *, stage, system, user, schema, effort="medium", max_tokens=None):
        ids = [
            line.split("finding_id: ")[1].strip()
            for line in user.splitlines()
            if line.startswith("finding_id: ")
        ]
        return interp.InterpretationBatch(
            items=[
                interp.Interpretation(
                    finding_id=i,
                    description=self.text,
                    alternative_explanations=["Shared control."],
                    recommended_action="Check.",
                    proposed_severity="minor",
                    proposed_confidence="moderate",
                    justification="j",
                )
                for i in ids
            ]
        )


def test_interpreter_number_guard() -> None:
    good = _finding("DATA-001", "DATA", "sequence")
    stats = interp.interpret(
        FakeInterpClient("All 147 values in B2:B20 and D2:D20 agree (max abs diff 0.0)."),
        [good],
        {},
        None,
    )
    assert stats["interpreted"] == 1 and good.description.startswith("All 147")
    assert good.llm_review["interpreter"]["accepted"] is True
    bad = _finding("DATA-002", "DATA", "sequence")
    before = bad.description
    stats = interp.interpret(
        FakeInterpClient("About 93% of the 158 values agree."), [bad], {}, None
    )
    assert stats["rejected_numbers"] == 1 and bad.description == before
    assert bad.llm_review["interpreter"]["accepted"] is False
    assert (
        interp.unknown_numbers("Fig. 2a, n = 5, 2024-12-01", {"2", "5", "2024", "12", "1"}) == set()
    )


class Verdict(BaseModel):
    pass


class FakeVerifierClient:
    def __init__(self, verdict: str) -> None:
        self.verdict = verdict
        self.tool_names: list[str] = []

    def run_tools(self, *, stage, system, user, tools, handler, effort="high", max_turns=6):
        out = handler(
            "compare_ranges",
            {
                "file1": "sd.xlsx",
                "sheet1": "Figure 2a",
                "range1": "B2:B20",
                "file2": "sd.xlsx",
                "sheet2": "Figure 2a",
                "range2": "D2:D20",
            },
        )
        self.tool_names.append("compare_ranges")
        return "checked", [{"tool": "compare_ranges", "args": {}, "result": out}]

    def complete_structured(self, *, stage, system, user, schema, effort="high", max_tokens=None):
        return ver.Verification(
            verdict=self.verdict,
            severity="minor",
            confidence="confirmed" if self.verdict == "confirmed_independent" else "low",
            note="Recomputed the two ranges.",
            checks=["compare_ranges"],
            alternatives_tested=["shared control"],
        )


def test_verifier_applies_verdict(tmp_path: Path) -> None:
    bundle = write_bundle(random_spec(31), tmp_path / "bundle")
    inject(bundle, ["dup_sequence"], seed=31)
    audit = tmp_path / "audit"
    register_bundle(bundle, audit, copy_originals=False)
    settings = load_settings(environ={})
    settings.llm.enabled = False
    result = run_pipeline(audit, settings, citation_routes=registry_routes(), build_report=False)
    seq = next(f for f in result.findings if f.detector == "sequence" and f.status == "discrepancy")
    tools = AuditTools(audit)
    client = FakeVerifierClient("confirmed_independent")
    rec = ver.verify_finding(client, tools, seq)
    assert rec["verdict"] == "confirmed_independent" and seq.verification == "confirmed_independent"
    assert seq.confidence == "confirmed" and seq.severity == "minor"
    assert seq.llm_review["verifier"]["previous"]["confidence"] in (
        "high",
        "moderate",
        "confirmed",
        "low",
    )
    refuted = FakeVerifierClient("refuted")
    rec = ver.verify_finding(refuted, tools, seq)
    assert seq.status == "review" and seq.verification == "refuted"
    chosen = ver.select_for_verification(result.findings, ["discrepancy"], "minor", 2)
    assert len(chosen) <= 2


def test_tools_on_synthetic_audit(tmp_path: Path) -> None:
    bundle = write_bundle(random_spec(32), tmp_path / "bundle")
    audit = tmp_path / "audit"
    manifest = register_bundle(bundle, audit, copy_originals=False)
    parse_bundle_manuscript(audit, manifest)
    settings = load_settings(environ={})
    settings.llm.enabled = False
    run_pipeline(audit, settings, citation_routes=registry_routes(), build_report=False)
    t = AuditTools(audit)
    files = json.loads(t.call("list_files", {}))
    xlsx = next(f["path"] for f in files if f["path"].endswith(".xlsx"))
    sheets = json.loads(t.call("list_sheets", {"file": xlsx}))
    sheet, blocks = next(iter(sheets.items()))
    rng = blocks[0]["range"]
    peek = json.loads(t.call("peek_range", {"file": xlsx, "sheet": sheet, "range": rng}))
    assert peek["rows"] and "headers" in peek
    cmp = json.loads(
        t.call(
            "compare_ranges",
            {
                "file1": xlsx,
                "sheet1": sheet,
                "range1": rng,
                "file2": xlsx,
                "sheet2": sheet,
                "range2": rng,
            },
        )
    )
    assert cmp["equal"] == cmp["compared"] > 0 and cmp["max_abs_diff"] == 0.0
    assert "error" not in json.loads(t.call("get_reference", {"index": 1}))
    assert json.loads(t.call("search_text", {"query": "independently"}))
    assert "error" in json.loads(t.call("get_caption", {"fig_id": "Fig99"}))
    assert "error" in json.loads(t.call("nonexistent", {}))


def test_pipeline_no_llm_builds_report(tmp_path: Path) -> None:
    bundle = write_bundle(random_spec(33), tmp_path / "bundle")
    inject(bundle, ["dup_sequence", "ref_wrong_year"], seed=33)
    audit = tmp_path / "audit"
    manifest = register_bundle(bundle, audit, copy_originals=False)
    parse_bundle_manuscript(audit, manifest)
    settings = load_settings(environ={})
    settings.llm.enabled = False
    result = run_pipeline(audit, settings, citation_routes=registry_routes())
    assert result.stages["mapper"]["rows"] >= 1  # sheet names 'Fig1' etc. link to captions
    assert result.stages["interpreter"] == {"skipped": "LLM disabled or unavailable"}
    for name in (
        "full_audit_report.html",
        "audit_findings.xlsx",
        "executive_summary.md",
        "data_duplication_report.tsv",
        "citation_verification_report.tsv",
    ):
        assert (audit / name).exists(), name
    html = (audit / "full_audit_report.html").read_text()
    ids = {f.finding_id for f in result.findings if f.status == "discrepancy"}
    assert ids and all(i in html for i in ids)
    assert "Executive summary" in html and "Evidence map" in html
    summary = json.loads((audit / "audit_summary.json").read_text())
    assert summary["n_findings"] == len(result.findings)
    paths = build_report(audit)
    assert set(paths) >= {"full_audit_report.html", "audit_findings.xlsx"}
