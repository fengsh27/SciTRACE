from __future__ import annotations

import csv
from pathlib import Path

from scitrace.bench.generate import random_spec, write_bundle
from scitrace.bench.inject import inject
from scitrace.bench.references import registry_routes
from scitrace.config import load_settings
from scitrace.engines.runner import run_data_audit
from scitrace.ingest.manifest import register_bundle
from scitrace.report.findings_io import read_findings


def test_clean_synthetic_bundle_yields_no_reportable_findings(tmp_path: Path) -> None:
    bundle = write_bundle(random_spec(seed=11), tmp_path / "bundle")
    audit = tmp_path / "audit"
    register_bundle(bundle, audit, copy_originals=False)
    settings = load_settings(environ={})
    settings.llm.enabled = False
    summary = run_data_audit(audit, settings, citation_routes=registry_routes())
    assert summary.n_blocks >= 6 and summary.n_vectors > 0
    assert all(f.status in ("consistent", "unassessable") for f in summary.findings)
    assert (audit / "parsed" / "cells.parquet").exists()
    assert (audit / "findings.tsv").exists()
    assert len(list((audit / "engine_results").glob("*.json"))) == 5  # DATA x2, RNG, IMG, CIT


def test_injected_bundle_findings_round_trip(tmp_path: Path) -> None:
    bundle = write_bundle(random_spec(seed=12), tmp_path / "bundle")
    inject(bundle, ["dup_sequence", "derived_column", "stale_cached"], seed=12)
    audit = tmp_path / "audit"
    register_bundle(bundle, audit, copy_originals=False)
    settings = load_settings(environ={})
    settings.llm.enabled = False
    summary = run_data_audit(audit, settings, citation_routes=registry_routes())
    detectors = {f.detector for f in summary.findings if f.status in ("discrepancy", "review")}
    assert {"sequence", "derived", "stale"} <= detectors
    again = read_findings(audit)
    assert [f.finding_id for f in again] == [f.finding_id for f in summary.findings]
    with (audit / "findings.tsv").open() as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    assert len(rows) == len(summary.findings)
    assert all(r["finding_id"].startswith(("DATA-", "CIT-")) for r in rows)
    for f in summary.findings:
        assert all(q.engine_result_id in f.engine_result_ids for q in f.quantitative_evidence)


def test_bundle_without_source_data_is_unassessable(tmp_path: Path) -> None:
    from tests.conftest import make_pdf

    bundle = tmp_path / "b"
    bundle.mkdir()
    make_pdf(bundle / "manuscript.pdf")
    audit = tmp_path / "audit"
    register_bundle(bundle, audit, copy_originals=False)
    settings = load_settings(environ={})
    settings.citations.enabled = False
    summary = run_data_audit(audit, settings)
    assert [f.status for f in summary.findings] == ["unassessable"]
