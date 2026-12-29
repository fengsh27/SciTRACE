"""IMG stage: collect images, split panels, run the duplication engine, emit findings."""

from __future__ import annotations

import json
from pathlib import Path

from scitrace.config import Settings
from scitrace.engines import imagedup as img
from scitrace.engines.base import make_result, timed
from scitrace.ingest.images import ImageSet, Panel, build_image_set
from scitrace.schemas.document import Document
from scitrace.schemas.findings import EngineResult, Finding, Location, QuantitativeEvidence
from scitrace.schemas.manifest import Manifest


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
        except Exception:  # noqa: BLE001 - a manuscript that cannot be parsed is not fatal here
            return None
    return None


def run_image_audit(
    audit_dir: Path | str, settings: Settings
) -> tuple[list[Finding], EngineResult | None, ImageSet]:
    audit = Path(audit_dir)
    manifest = Manifest.model_validate_json((audit / "manifest.json").read_text())
    document = _load_document(audit, manifest)
    supp_files = [f.path for f in manifest.by_kind("supplementary_image")]
    ids = _Ids("IMG")
    image_set = build_image_set(audit, document, supp_files, bundle_path=manifest.bundle_path)
    (audit / "parsed").mkdir(exist_ok=True)
    (audit / "parsed" / "panels.json").write_text(
        json.dumps(
            {
                "images": [vars(i) for i in image_set.images],
                "panels": [p.to_dict() for p in image_set.panels],
                "notes": image_set.notes,
            },
            indent=2,
        )
    )
    if not image_set.panels:
        finding = Finding(
            finding_id=ids.next(),
            module="IMG",
            detector="coverage",
            status="unassessable",
            title="No raster images available",
            description="Neither the manuscript nor the supplementary files contained raster "
            "images; vector figures cannot be assessed by this module.",
            severity="informational",
            confidence="confirmed",
        )
        return [finding], None, image_set

    with timed() as t:
        out = img.run_imagedup(
            image_set.panels, settings.images, overlay_dir=audit / "image_comparisons"
        )
    result = make_result(
        img.ENGINE,
        img.VERSION,
        settings.images.model_dump(),
        [Location(file=i.file, image_id=i.image_id) for i in image_set.images],
        out.to_dict(),
        n_comparisons_tested=out.n_pairs_hashed + out.n_pairs_sift,
        runtime_s=t["runtime_s"],
    )
    findings = image_findings(out, image_set.panels, result.result_id, ids)
    return findings, result, image_set


def _loc(p: Panel, region: tuple[int, int, int, int] | None = None) -> Location:
    x0, y0, _, _ = p.bbox
    bbox = p.bbox
    if region:
        bbox = (x0 + region[0], y0 + region[1], x0 + region[2], y0 + region[3])
    bbox = tuple(int(v) for v in bbox)  # numpy ints are rejected by pydantic
    return Location(file=p.file, fig_id=p.fig_id, image_id=p.image_id, bbox=bbox)


def _scalars(d: dict) -> dict:
    """Evidence values must be scalars; lists and tuples (regions, sizes) become JSON strings."""
    return {
        k: (v if isinstance(v, int | float | str) or v is None else json.dumps(v))
        for k, v in d.items()
    }


def _describe(p: Panel) -> str:
    fig = f" ({p.fig_id})" if p.fig_id else ""
    return f"{p.file}{fig} panel {p.panel_id.rsplit('_p', 1)[-1]} at {p.bbox}, {p.content_type}"


def image_findings(
    out: img.ImageDupOutput, panels: list[Panel], rid: str, ids: _Ids
) -> list[Finding]:
    by_id = {p.panel_id: p for p in panels}
    findings: list[Finding] = []
    multiplicity = {
        "n_panels": out.n_panels,
        "pairs_hashed": out.n_pairs_hashed,
        "pairs_sift": out.n_pairs_sift,
    }
    # group whole-image copies (every panel of A matches a panel of B) into one finding
    groups: dict[tuple[str, str], list[img.ImageMatch]] = {}
    singles: list[img.ImageMatch] = []
    for m in out.matches:
        if m.kind in ("exact", "perceptual"):
            p1, p2 = by_id[m.panel1], by_id[m.panel2]
            groups.setdefault(tuple(sorted((p1.image_id, p2.image_id))), []).append(m)
        else:
            singles.append(m)
    for (i1, i2), ms in groups.items():
        if len(ms) >= 3:
            findings.append(_group_finding(ms, i1, i2, by_id, rid, ids, multiplicity))
        else:
            singles.extend(ms)

    # a panel resembling three or more others in its own figure is a grid of similar fields
    # (channels, time points, conditions) rather than a duplicated panel
    partners: dict[str, set[str]] = {}
    for m in singles:
        if m.kind != "copy_move" and by_id[m.panel1].image_id == by_id[m.panel2].image_id:
            partners.setdefault(m.panel1, set()).add(m.panel2)
            partners.setdefault(m.panel2, set()).add(m.panel1)
    hubs = {pid for pid, s in partners.items() if len(s) >= 3}
    grid: dict[str, list[img.ImageMatch]] = {}
    rest: list[img.ImageMatch] = []
    for m in singles:
        if m.kind != "copy_move" and (m.panel1 in hubs or m.panel2 in hubs):
            grid.setdefault(by_id[m.panel1].image_id, []).append(m)
        else:
            rest.append(m)
    for image_id, ms in grid.items():
        p0 = by_id[ms[0].panel1]
        pids = sorted({x for m in ms for x in (m.panel1, m.panel2)})
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="IMG",
                detector="image_geometric",
                status="review",
                title=f"{len(pids)} mutually similar panels within {p0.fig_id or image_id}",
                locations=[_loc(by_id[x]) for x in pids[:12]],
                description=f"{len(ms)} pairwise matches among {len(pids)} panels of {p0.file} "
                f"({p0.fig_id or image_id}). Panels of one figure that all resemble each other are "
                "usually the same field in several channels, time points or conditions; review "
                "the overlays rather than treating each pair as a duplication.",
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values=_scalars(
                            {"n_pairs": len(ms), "n_panels": len(pids), **multiplicity}
                        ),
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "Same field imaged in several channels (looks alike in greyscale)",
                    "Time series or dose series of one preparation",
                    "Shared layout: blots or plots with identical lane or axis structure",
                ],
                recommended_action="Check the caption for the panel structure; inspect overlays.",
                severity="minor",
                confidence="moderate",
                evidence_artifacts=[m.overlay for m in ms[:3] if m.overlay],
                engine_result_ids=[rid],
            )
        )
    singles = rest

    for m in singles:
        p1, p2 = by_id[m.panel1], by_id[m.panel2]
        if m.kind == "copy_move":
            findings.append(
                Finding(
                    finding_id=ids.next(),
                    module="IMG",
                    detector="image_copy_move",
                    status="review",
                    title="Repeated patch within one panel",
                    locations=[_loc(p1, m.region1), _loc(p1, m.region2)],
                    description=f"{_describe(p1)}: {m.detail['matches']} keypoint matches share "
                    f"one offset of {m.detail['offset']} px between regions {m.region1} and "
                    f"{m.region2}.",
                    quantitative_evidence=[
                        QuantitativeEvidence(
                            values=_scalars({**m.detail, **multiplicity}), engine_result_id=rid
                        )
                    ],
                    alternative_explanations=[
                        "Repetitive biological structure or texture (cells, fibres, lanes)",
                        "Periodic imaging artefact or tiled background",
                    ],
                    recommended_action="Inspect the overlay; request the original image file.",
                    severity="moderate",
                    confidence="moderate",
                    evidence_artifacts=[m.overlay] if m.overlay else [],
                    engine_result_ids=[rid],
                )
            )
            continue
        explained = m.explained_by
        same_fig = p1.fig_id and p1.fig_id == p2.fig_id
        if m.kind == "exact":
            title = "Identical image panels" + (
                " after a flip or rotation" if m.transform != "identity" else ""
            )
            sev, conf, status = "major", "high", "discrepancy"
        elif m.kind == "perceptual":
            title = "Near-identical image panels" + (
                f" ({m.transform})" if m.transform != "identity" else ""
            )
            sev, conf, status = "major", ("high" if m.score >= 0.95 else "moderate"), "discrepancy"
        else:
            d = m.detail
            title = (
                "Overlapping image content under rotation or scaling"
                if m.transform == "similarity"
                else "Overlapping image content (shifted or cropped copy)"
            )
            strong = d["inliers"] >= 40 and max(d["region_fraction1"], d["region_fraction2"]) >= 0.5
            sev, conf, status = (
                ("major" if strong else "moderate"),
                ("high" if strong else "moderate"),
                "discrepancy",
            )
        if explained:
            status, sev = "consistent", "informational"
        elif m.detail.get("colour_channels_differ"):
            status, sev, conf = "review", "minor", "moderate"
            title += " (different colour channels: possibly one field shown per channel)"
        elif m.kind == "geometric" and m.detail.get("layout_prone"):
            status, sev, conf = "review", "minor", "low"
            title += " (plot or drawing: shared axes and labels match too)"
        elif m.kind == "geometric" and m.detail.get("possible_inset"):
            status, sev, conf = "review", "minor", "moderate"
            title += " (strong scale change: possibly a magnified inset of the other panel)"
        elif m.kind == "geometric" and m.detail.get("ncc", 1.0) < 0.9:
            status, sev, conf = "review", "moderate", "moderate"
            title += " (similar but not pixel-identical: same field or related images)"
        detail = {k: v for k, v in m.detail.items() if k != "matrix"}
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="IMG",
                detector=f"image_{m.kind}",
                status=status,
                title=title,
                locations=[_loc(p1, m.region1), _loc(p2, m.region2)],
                description=f"{_describe(p1)} and {_describe(p2)}: {m.kind} match, transform "
                f"{m.transform}, score {m.score}, {detail}"
                + (f". Explained by: {explained}." if explained else ".")
                + (" Both panels belong to the same figure." if same_fig else ""),
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values=_scalars({"score": m.score, **detail, **multiplicity}),
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "The same control or reference image shown in two panels and disclosed in "
                    "the caption",
                    "Preprint-to-publication or supplementary reuse of one figure",
                    "Publisher-supplied figure file duplicating the embedded figure",
                ],
                recommended_action="Compare the overlay with the captions; ask for the original "
                "images.",
                severity=sev,
                confidence=conf,
                evidence_artifacts=[m.overlay] if m.overlay else [],
                engine_result_ids=[rid],
            )
        )
    return findings


def _group_finding(ms, i1, i2, by_id, rid, ids, multiplicity) -> Finding:
    first = ms[0]
    p1, p2 = by_id[first.panel1], by_id[first.panel2]
    explained = next((m.explained_by for m in ms if m.explained_by), None)
    locs: list[Location] = []
    for m in ms[:10]:
        locs.append(_loc(by_id[m.panel1]))
        locs.append(_loc(by_id[m.panel2]))
    return Finding(
        finding_id=ids.next(),
        module="IMG",
        detector="image_exact" if all(m.kind == "exact" for m in ms) else "image_perceptual",
        status="consistent" if explained else "discrepancy",
        title=f"{len(ms)} panels of {p1.file} duplicated in {p2.file}",
        locations=locs,
        description=f"{len(ms)} panel pairs between image {i1} ({p1.fig_id or '?'}) and image {i2} "
        f"({p2.fig_id or '?'}) are identical or near-identical"
        + (f". Explained by: {explained}." if explained else "."),
        quantitative_evidence=[
            QuantitativeEvidence(
                values=_scalars(
                    {"n_pairs": len(ms), "min_score": min(m.score for m in ms), **multiplicity}
                ),
                engine_result_id=rid,
            )
        ],
        alternative_explanations=[
            "The same figure supplied in two files",
            "Reused figure disclosed in the text",
        ],
        recommended_action="Confirm which file is the figure of record.",
        severity="informational" if explained else "major",
        confidence="high",
        evidence_artifacts=[m.overlay for m in ms[:3] if m.overlay],
        engine_result_ids=[rid],
    )
