"""Score detector output against ground truth on synthetic bundles."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from scitrace.bench.generate import random_spec, write_bundle
from scitrace.bench.inject import ANOMALY_TYPES, EXPECTED_DETECTOR, inject
from scitrace.bench.references import registry_routes
from scitrace.config import Settings
from scitrace.engines.runner import run_data_audit
from scitrace.ingest.manifest import register_bundle
from scitrace.ingest.tabular import parse_range
from scitrace.schemas.findings import Finding

REPORTABLE = {"discrepancy", "review"}


def ranges_overlap(a: str, b: str) -> bool:
    r1, c1, r2, c2 = parse_range(a)
    s1, d1, s2, d2 = parse_range(b)
    return not (r2 < s1 or s2 < r1 or c2 < d1 or d2 < c1)


def finding_hits(f: Finding, gt: dict) -> bool:
    if f.detector not in EXPECTED_DETECTOR.get(gt["type"], ()):
        return False
    for loc in f.locations:
        for g in gt["locations"]:
            if "ref_index" in g:
                if loc.ref_index == g["ref_index"]:
                    return True
                continue
            if "bbox" in g:
                if loc.file == g["file"] and loc.bbox and _boxes_overlap(loc.bbox, g["bbox"]):
                    return True
                continue
            if (
                loc.file == g["file"]
                and loc.sheet == g.get("sheet")
                and loc.range
                and ranges_overlap(loc.range, g["range"])
            ):
                return True
    return False


def _boxes_overlap(a, b) -> bool:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix = max(0, min(ax1, bx1) - max(ax0, bx0))
    iy = max(0, min(ay1, by1) - max(ay0, by0))
    inter = ix * iy
    smaller = min((ax1 - ax0) * (ay1 - ay0), (bx1 - bx0) * (by1 - by0))
    return smaller > 0 and inter / smaller >= 0.3


@dataclass
class Score:
    tp: int = 0
    fp: int = 0
    fn: int = 0

    @property
    def precision(self) -> float | None:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else None

    @property
    def recall(self) -> float | None:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else None


@dataclass
class BenchResult:
    per_detector: dict[str, Score] = field(default_factory=dict)
    clean_findings: int = 0
    clean_bundles: int = 0
    injected_bundles: int = 0
    missed: list[dict] = field(default_factory=list)
    false_positives: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "per_detector": {
                k: {
                    "tp": s.tp,
                    "fp": s.fp,
                    "fn": s.fn,
                    "precision": s.precision,
                    "recall": s.recall,
                }
                for k, s in sorted(self.per_detector.items())
            },
            "clean_bundles": self.clean_bundles,
            "clean_findings": self.clean_findings,
            "injected_bundles": self.injected_bundles,
            "missed": self.missed,
            "false_positives": self.false_positives,
        }


def score_bundle(
    findings: list[Finding], ground_truth: list[dict], result: BenchResult, tag: str
) -> None:
    reportable = [f for f in findings if f.status in REPORTABLE and f.detector]
    matched: set[str] = set()
    for gt in ground_truth:
        det = EXPECTED_DETECTOR[gt["type"]][0]
        score = result.per_detector.setdefault(det, Score())
        hits = [f for f in reportable if finding_hits(f, gt)]
        if hits:
            score.tp += 1
            matched.update(f.finding_id for f in hits)
        else:
            score.fn += 1
            result.missed.append({"bundle": tag, **gt})
    for f in reportable:
        if f.finding_id in matched:
            continue
        result.per_detector.setdefault(f.detector, Score()).fp += 1
        result.false_positives.append(
            {
                "bundle": tag,
                "detector": f.detector,
                "title": f.title,
                "locations": [loc.model_dump(exclude_none=True) for loc in f.locations[:4]],
            }
        )


def run_benchmark(
    work_dir: Path | str,
    settings: Settings,
    *,
    n_bundles: int = 5,
    seed: int = 0,
    types: list[str] | None = None,
    keep: bool = False,
) -> BenchResult:
    work = Path(work_dir)
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    types = types or ANOMALY_TYPES
    result = BenchResult()
    settings = settings.model_copy(deep=True)
    settings.llm.enabled = False  # the benchmark never calls the gateway (claims are not injected)
    routes = registry_routes()  # the citation stage answers from the fixed registry, not the web
    for i in range(n_bundles):
        for injected in (False, True):
            tag = f"{'inj' if injected else 'clean'}_{i:02d}"
            bundle = write_bundle(random_spec(seed + i), work / "bundles" / tag)
            gt = [a.__dict__ for a in inject(bundle, types, seed=seed + i)] if injected else []
            audit = work / "audits" / tag
            register_bundle(bundle, audit, copy_originals=False)
            summary = run_data_audit(audit, settings, citation_routes=routes)
            if injected:
                result.injected_bundles += 1
                score_bundle(summary.findings, gt, result, tag)
            else:
                result.clean_bundles += 1
                score_bundle(summary.findings, [], result, tag)
                result.clean_findings += sum(1 for f in summary.findings if f.status in REPORTABLE)
    (work / "benchmark_results.json").write_text(json.dumps(result.to_dict(), indent=2))
    if not keep:
        shutil.rmtree(work / "bundles", ignore_errors=True)
        shutil.rmtree(work / "audits", ignore_errors=True)
    return result
