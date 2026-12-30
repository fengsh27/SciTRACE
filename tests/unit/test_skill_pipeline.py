"""The scitrace skill's session-driven LLM stages (.claude/skills/scitrace/scripts/llm_pipeline.py):
rounds stop at the first stage without responses, packets are written, responses are validated
and go through the stage guards, and the final round writes findings, summary and report. No
gateway, no network (citations offline, registry routes)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from scitrace.bench.generate import random_spec, write_bundle
from scitrace.bench.inject import inject
from scitrace.bench.references import registry_routes
from scitrace.config import load_settings
from scitrace.ingest.manifest import register_bundle
from scitrace.ingest.manuscript import parse_bundle_manuscript
from scitrace.pipeline import run_pipeline

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".claude" / "skills" / "scitrace" / "scripts" / "llm_pipeline.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("llm_pipeline", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(m)
    return m


def _settings():
    s = load_settings(environ={})
    s.citations.offline = True  # no network: cited works have no cached text -> C6
    return s


def _baseline(tmp_path: Path) -> Path:
    bundle = write_bundle(random_spec(41), tmp_path / "bundle")
    inject(bundle, ["dup_sequence", "ref_wrong_year"], seed=41)
    audit = tmp_path / "audit"
    manifest = register_bundle(bundle, audit, copy_originals=False)
    parse_bundle_manuscript(audit, manifest)
    s = _settings()
    s.llm.enabled = False
    run_pipeline(audit, s, citation_routes=registry_routes())
    return audit


def _answer(audit: Path, stage: str, make):
    pend = audit / "llm_work" / "pending" / stage
    n = 0
    for p in sorted(pend.glob("*.json")):
        packet = json.loads(p.read_text())
        Path(packet["response_path"]).write_text(json.dumps(make(packet)))
        n += 1
    return n


def test_rounds_collect_validate_and_finish(tmp_path: Path, mod) -> None:
    audit = _baseline(tmp_path)
    s = _settings()
    s.agents.max_findings_per_stage = 3

    # round 1: mapper and claim_split are requested together; nothing else
    r1 = mod.run_round(audit, s)
    assert r1["status"] == "pending" and set(r1["pending"]) == {"mapper", "claim_split"}
    assert (audit / "llm_work" / "findings_base.json").exists()
    idx = json.loads((audit / "llm_work" / "pending" / "INDEX.json").read_text())
    assert idx["pending"]["mapper"] == 1
    packet = json.loads(
        next((audit / "llm_work" / "pending" / "mapper").glob("*.json")).read_text()
    )
    assert (
        "Captions and methods" in packet["user"]
        and "rows" in packet["response_schema"]["properties"]
    )

    # an invalid response is reported back as a validation error, not applied
    Path(packet["response_path"]).write_text(json.dumps({"rows": [{"kind": 7}]}))
    r1b = mod.run_round(audit, s)
    assert r1b["status"] == "pending"
    packet2 = json.loads(
        next((audit / "llm_work" / "pending" / "mapper").glob("*.json")).read_text()
    )
    assert "validation_error" in packet2

    # valid answers: one verbatim declaration (kept) and one invented span (unresolved)
    caption = packet["user"].split("\n")[2]
    span = caption.split("] ", 1)[1][:40]
    Path(packet["response_path"]).write_text(
        json.dumps(
            {
                "rows": [
                    {
                        "kind": "sample_size",
                        "text": span,
                        "fig_id": None,
                        "panel": None,
                        "rationale": "t",
                    },
                    {
                        "kind": "shared_control",
                        "text": "this sentence is not in the manuscript",
                        "rationale": "x",
                    },
                ]
            }
        )
    )
    _answer(audit, "claim_split", lambda p: {"contexts": []})  # fallback: one claim per sentence
    r2 = mod.run_round(audit, s)
    # offline: no source text, so no judge calls; the interpreter is next
    assert r2["status"] == "pending" and set(r2["pending"]) == {"interpreter"}, r2
    emap = json.loads((audit / "parsed" / "evidence_map.json").read_text())
    kinds = {(r["kind"], r["status"]) for r in emap["rows"]}
    assert ("sample_size", "confirmed") in kinds and ("shared_control", "unresolved") in kinds

    # interpreter: one item with a new number is rejected, one clean item accepted
    def interp(p):
        ids = [
            line.split(": ", 1)[1]
            for line in p["user"].splitlines()
            if line.startswith("finding_id: ")
        ]
        items = []
        for i, fid in enumerate(ids):
            items.append(
                {
                    "finding_id": fid,
                    "description": "Rewritten prose with 987654 cells."
                    if i == 0
                    else "Rewritten prose without numbers.",
                    "alternative_explanations": ["a shared control", "a tool export"],
                    "recommended_action": "Open the sheet.",
                    "proposed_severity": "minor",
                    "proposed_confidence": "moderate",
                    "justification": "test",
                }
            )
        return {"items": items}

    assert _answer(audit, "interpreter", interp) >= 1
    r3 = mod.run_round(audit, s)
    assert r3["status"] == "pending" and set(r3["pending"]) == {"verifier"}, r3
    vp = json.loads(next((audit / "llm_work" / "pending" / "verifier").glob("*.json")).read_text())
    assert vp["finding_id"].startswith(("DATA", "CIT", "RNG", "IMG")) and vp["tools"]

    # verifier: transcript from the tool log, verdict embedded in the response
    def verdict(p):
        log = Path(p["tool_log"])
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(
            json.dumps({"tool": "search_text", "args": {"query": "control"}, "result": "{}"}) + "\n"
        )
        return {
            "prose": "Checked the caption and the ranges.",
            "verdict": {
                "verdict": "refuted",
                "severity": "informational",
                "confidence": "confirmed",
                "note": "The caption declares the reuse.",
                "checks": ["get_caption", "compare_ranges"],
                "alternatives_tested": ["shared control"],
            },
        }

    n_ver = _answer(audit, "verifier", verdict)
    r4 = mod.run_round(audit, s)
    assert r4["status"] == "complete", r4
    assert r4["stages"]["verifier"]["verdicts"] == {"refuted": n_ver}
    assert r4["stages"]["interpreter"]["rejected_numbers"] >= 1
    findings = json.loads((audit / "findings.json").read_text())
    refuted = [f for f in findings if f.get("verification") == "refuted"]
    assert len(refuted) == n_ver and all(f["llm_review"]["verifier"]["tool_calls"] for f in refuted)
    assert any(
        (f.get("llm_review") or {}).get("interpreter", {}).get("rejected_numbers") for f in findings
    )
    summary = json.loads((audit / "audit_summary.json").read_text())
    assert summary["llm_mode"] == "claude-code-skill" and "claims" in summary["stages"]
    assert (audit / "full_audit_report.html").exists()
    assert not (audit / "llm_work" / "pending").exists()
    log = (audit / "llm_calls.jsonl").read_text().splitlines()
    assert any('"protocol": "skill"' in line for line in log)

    # a repeated final round is idempotent
    r5 = mod.run_round(audit, s)
    assert r5["status"] == "complete" and r5["findings"] == r4["findings"]


def test_key_is_stable_and_placeholders_are_neutral(mod) -> None:
    from scitrace.agents.claims import Judgement
    from scitrace.agents.interpreter import InterpretationBatch

    assert mod.key_for("interpreter", "abc") == mod.key_for("interpreter", "abc")
    assert mod.key_for("interpreter", "abc") != mod.key_for("verifier", "abc")
    j = mod._placeholder("claim_judge_retry", Judgement)
    assert j.code == "C0" and j.quote and "pending" in j.quote
    assert mod._placeholder("interpreter", InterpretationBatch).items == []
