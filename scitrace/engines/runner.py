"""Run the deterministic engines (DATA, RNG, IMG, CIT) on an ingested audit directory.

Template findings only: prose here is fixed text filled with engine numbers. The interpreter
(M5) rewrites description and alternatives but may not change any number.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from scitrace.config import Settings
from scitrace.engines import duplication as dup
from scitrace.engines import randomness as rng
from scitrace.engines import relationships as rel
from scitrace.engines.base import make_result, timed
from scitrace.engines.vectors import NumericVector, extract_vectors
from scitrace.ingest.tabular import CellTable, TabularIngestError, parse_range
from scitrace.report.findings_io import write_engine_result, write_findings
from scitrace.schemas.findings import EngineResult, Finding, Location, QuantitativeEvidence
from scitrace.schemas.manifest import Manifest


@dataclass
class AuditSummary:
    audit_dir: str
    n_files: int
    n_blocks: int
    n_vectors: int
    findings: list[Finding]
    engine_results: list[EngineResult]
    notes: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for f in self.findings:
            out[f.status] = out.get(f.status, 0) + 1
        return out


class _Ids:
    def __init__(self, module: str) -> None:
        self.module, self.n = module, 0

    def next(self) -> str:
        self.n += 1
        return f"{self.module}-{self.n:03d}"


def _source_files(manifest: Manifest, audit: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    originals = audit / "originals"
    for entry in manifest.by_kind("source_data"):
        candidate = originals / entry.path
        if not candidate.exists():
            candidate = Path(manifest.bundle_path) / entry.path
        files[entry.path] = candidate
    return files


def run_data_audit(
    audit_dir: Path | str, settings: Settings, citation_routes: list | None = None
) -> AuditSummary:
    """citation_routes: scholarly routes to use instead of the HTTP ones (benchmark, tests)."""
    audit = Path(audit_dir)
    manifest = Manifest.model_validate_json((audit / "manifest.json").read_text())
    files = _source_files(manifest, audit)
    ids = _Ids("DATA")
    findings: list[Finding] = []
    results: list[EngineResult] = []
    notes: list[str] = []

    if not files:
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="DATA",
                detector="coverage",
                status="unassessable",
                title="No source data files in the bundle",
                description="The DATA module needs at least one workbook or CSV file "
                "under source_data/.",
                recommended_action="Request source data from the authors.",
                severity="informational",
                confidence="confirmed",
            )
        )
        write_findings(findings, audit)
        return AuditSummary(str(audit), 0, 0, 0, findings, results, notes)

    loadable: list[tuple[Path, str]] = []
    for rel_path, path in files.items():
        try:
            from scitrace.ingest.tabular import load_sheet_cells

            load_sheet_cells(path, rel_path)
            loadable.append((path, rel_path))
        except TabularIngestError as exc:
            notes.append(str(exc))
            findings.append(
                Finding(
                    finding_id=ids.next(),
                    module="DATA",
                    detector="coverage",
                    status="unassessable",
                    title=f"Could not read {rel_path}",
                    description=str(exc),
                    locations=[Location(file=rel_path)],
                    severity="informational",
                    confidence="confirmed",
                )
            )
    table = CellTable.from_files(loadable)
    table.save(audit / "parsed")
    vectors = extract_vectors(
        table,
        min_length=settings.duplication.min_sequence_length,
        max_rows_for_row_vectors=settings.duplication.max_rows_for_row_vectors,
    )

    with timed() as t_rel:
        rel_out = rel.run_relationships(table, {r: p for p, r in loadable}, settings.relationships)
    rel_result = make_result(
        rel.ENGINE,
        rel.VERSION,
        settings.relationships.model_dump(),
        [Location(file=r) for _, r in loadable],
        rel_out.to_dict(),
        n_comparisons_tested=rel_out.n_candidate_fits,
        runtime_s=t_rel["runtime_s"],
    )
    results.append(rel_result)

    with timed() as t_dup:
        dup_out = dup.run_duplication(
            table, vectors, settings.duplication, derived_columns=rel_out.derived_column_keys()
        )
    dup_result = make_result(
        dup.ENGINE,
        dup.VERSION,
        settings.duplication.model_dump(),
        [Location(file=r) for _, r in loadable],
        dup_out.to_dict(),
        n_comparisons_tested=dup_out.n_pair_comparisons + dup_out.n_affine_fits,
        runtime_s=t_dup["runtime_s"],
    )
    results.append(dup_result)

    findings.extend(_duplication_findings(dup_out, vectors, table, dup_result.result_id, ids))
    findings.extend(_relationship_findings(rel_out, rel_result.result_id, ids))

    per_value_decimals = _per_value_decimals(table, vectors)
    exclude = (
        {(m.vid1, m.vid2) for m in dup_out.affine}
        | {(m.vid1, m.vid2) for m in dup_out.reordered}
        | {(m.vid1, m.vid2) for m in dup_out.sequences}
    )
    exclude |= {(b, a) for a, b in exclude}
    derived_vids = {
        v.vid
        for v in vectors
        if v.orientation == "col" and (v.file, v.sheet, v.index) in rel_out.derived_column_keys()
    }
    with timed() as t_rng:
        rng_out = rng.run_randomness(
            vectors,
            settings.randomness,
            per_value_decimals=per_value_decimals,
            exclude_pairs=exclude,
            derived_vids=derived_vids,
        )
    rng_result = make_result(
        rng.ENGINE,
        rng.VERSION,
        settings.randomness.model_dump(),
        [Location(file=r) for _, r in loadable],
        rng_out.to_dict(),
        n_comparisons_tested=rng_out.seed_search.get("seed_hypotheses_tested"),
        runtime_s=t_rng["runtime_s"],
    )
    results.append(rng_result)
    findings.extend(_randomness_findings(rng_out, vectors, rng_result.result_id, _Ids("RNG")))

    try:
        from scitrace.engines.image_runner import run_image_audit

        img_findings, img_result, _ = run_image_audit(audit, settings)
        findings.extend(img_findings)
        if img_result is not None:
            results.append(img_result)
    except Exception as exc:  # noqa: BLE001 - the IMG stage must not take the DATA findings down
        notes.append(f"image stage failed: {type(exc).__name__}: {exc}")

    if settings.citations.enabled:
        try:
            from scitrace.engines.citation_runner import run_citation_audit

            cit_findings, cit_result, _ = run_citation_audit(audit, settings, citation_routes)
            findings.extend(cit_findings)
            if cit_result is not None:
                results.append(cit_result)
        except Exception as exc:  # noqa: BLE001 - network stage must not take the rest down
            notes.append(f"citation stage failed: {type(exc).__name__}: {exc}")

    if settings.claims.enabled and settings.citations.enabled and settings.llm.enabled:
        try:
            from scitrace.engines.claim_runner import run_claim_audit

            n_cit = sum(1 for f in findings if f.module == "CIT")
            cl_findings, cl_result, _ = run_claim_audit(audit, settings, id_start=n_cit)
            findings.extend(cl_findings)
            if cl_result is not None:
                results.append(cl_result)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"claim stage failed: {type(exc).__name__}: {exc}")

    for stale_result in (audit / "engine_results").glob("*.json"):
        stale_result.unlink()  # results from earlier runs would otherwise accumulate
    for r in results:
        write_engine_result(r, audit)
    write_findings(findings, audit)
    (audit / "audit_summary.json").write_text(
        json.dumps(
            {
                "n_files": len(loadable),
                "n_blocks": len(table.blocks),
                "n_vectors": len(vectors),
                "n_findings": len(findings),
                "notes": notes,
            },
            indent=2,
        )
    )
    return AuditSummary(
        str(audit), len(loadable), len(table.blocks), len(vectors), findings, results, notes
    )


# -- template findings ----------------------------------------------------------------


def _sev_by_length(length: int) -> str:
    return "major" if length >= 12 else ("moderate" if length >= 8 else "minor")


def _duplication_findings(
    out: dup.DuplicationOutput, vectors: list[NumericVector], table: CellTable, rid: str, ids: _Ids
) -> list[Finding]:
    findings: list[Finding] = []
    by_vid = {v.vid: v for v in vectors}
    counts = dup.block_numeric_counts(table)
    multiplicity = {
        "windows_indexed": out.n_windows_indexed,
        "pair_comparisons": out.n_pair_comparisons,
    }

    for (b1, b2), g in dup.coverage_by_block_pair(out, vectors).items():
        cov1 = len(g["cells"][b1]) / counts.get(b1, 1)
        cov2 = len(g["cells"][b2]) / counts.get(b2, 1)
        whole = cov1 >= 0.9 and cov2 >= 0.9
        data_runs = [rg for rg in g["ranges"] if not rg[7] and not rg[8]]
        axis_runs = [rg for rg in g["ranges"] if rg[7] and not rg[8]]
        explained_runs = [rg for rg in g["ranges"] if rg[8]]
        locs = []
        shown = data_runs or axis_runs or explained_runs
        for f1, s1, r1, f2, s2, r2, _, _, _ in shown[:40]:
            locs.append(Location(file=f1, sheet=s1, range=r1))
            locs.append(Location(file=f2, sheet=s2, range=r2))
        explained = None
        if data_runs and g.get("same_header") and (cov1 >= 0.6 or cov2 >= 0.6):
            explained = (
                "same_table (identical column headers and most of one block covered: the same "
                "table, or a subset of it, supplied twice)"
            )
        if not explained and not data_runs:
            if any(rg[8] for rg in g["ranges"]):
                explained = next(rg[8] for rg in g["ranges"] if rg[8])
            elif g["declared_copy"]:
                explained = "formula_copy"
            else:
                explained = (
                    "axis_like (all shared ranges are strictly monotone, e.g. an x-axis column)"
                )
        n_runs = len(shown)
        max_len = max(rg[6] for rg in shown)
        same_block = b1 == b2
        what = (
            "Entire block duplicated"
            if whole
            else (
                "Repeated sequence within one block"
                if same_block
                else "Identical value sequence shared between blocks"
            )
        )
        if g["transposed"]:
            what += " (transposed)"
        desc = (
            f"{n_runs} shared run(s) of identical values, longest {max_len}; "
            f"covers {cov1:.0%} of {b1} and {cov2:.0%} of {b2}. "
            f"Ranges: "
            + "; ".join(
                f"{s1}!{r1} = {s2}!{r2} ({n})" for _, s1, r1, _, s2, r2, n, _, _ in shown[:10]
            )
            + (
                f". {len(axis_runs)} further shared range(s) are monotone axis columns."
                if data_runs and axis_runs
                else ""
            )
            + (
                f". {len(explained_runs)} further shared range(s) involve formula-derived or "
                "inferred-derived columns."
                if data_runs and explained_runs
                else ""
            )
        )
        if explained:
            status, sev, conf = "consistent", "informational", "high"
            desc += f". Explained by: {explained}."
        else:
            status, sev, conf = (
                "discrepancy",
                ("major" if whole else _sev_by_length(max_len)),
                "high",
            )
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="DATA",
                detector="sequence",
                status=status,
                title=what,
                locations=locs,
                description=desc,
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values={
                            "n_runs": n_runs,
                            "max_length": max_len,
                            "max_expected_by_chance": max(
                                m.expected_by_chance for m in g["matches"]
                            ),
                            "coverage_1": round(cov1, 3),
                            "coverage_2": round(cov2, 3),
                            **multiplicity,
                        },
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "Shared control or reference measurements disclosed in the methods",
                    "Exported derived table that duplicates raw values by construction",
                    "Copy-paste error during assembly of the source data file",
                ],
                recommended_action="Ask the authors which measurement the duplicated range "
                "belongs to and request raw instrument output.",
                severity=sev,
                confidence=conf,
                engine_result_ids=[rid],
            )
        )

    for m in out.reordered:
        v1, v2 = by_vid[m.vid1], by_vid[m.vid2]
        explained = m.explained_by
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="DATA",
                detector="reordered",
                status="consistent"
                if explained
                else (
                    "discrepancy" if m.distinct_ratio >= 0.75 and not m.same_header else "review"
                ),
                title="Same set of values in a different order"
                + (
                    " (same column header: likely the same table re-sorted)"
                    if m.same_header
                    else ""
                ),
                locations=[
                    Location(file=v1.file, sheet=v1.sheet, range=v1.full_range),
                    Location(file=v2.file, sheet=v2.sheet, range=v2.full_range),
                ],
                description=f"{v1.describe} and {v2.describe} contain the same {m.length} values "
                f"({m.distinct_values} distinct) in different orders"
                + (f". Explained by: {explained}." if explained else "."),
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values={"length": m.length, "distinct_values": m.distinct_values},
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "Sorted export of the same measurements",
                    "Legitimate re-use of a shared group",
                ],
                recommended_action="Confirm whether both ranges are meant to be the same "
                "measurements.",
                severity="informational"
                if explained
                else ("minor" if m.same_header else "moderate"),
                confidence="high",
                engine_result_ids=[rid],
            )
        )

    affine_groups: dict[tuple[str, str], list[dup.AffineMatch]] = {}
    for m in out.affine:
        v1, v2 = by_vid[m.vid1], by_vid[m.vid2]
        affine_groups.setdefault(tuple(sorted((v1.block_id, v2.block_id))), []).append(m)
    for (b1, b2), group in affine_groups.items():
        group.sort(key=lambda m: (-m.length, m.max_residual))
        if len(group) > 3:
            findings.append(_affine_group_finding(group, b1, b2, by_vid, rid, ids, out))
            continue
        for m in group:
            findings.append(_affine_finding(m, by_vid, rid, ids, out))

    for o in out.rare_overlaps:
        f1, s1, _ = o.block1.split("::")
        f2, s2, _ = o.block2.split("::")
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="DATA",
                detector="rare_values",
                status="review",
                title="Scattered high-precision values shared between two blocks",
                locations=[Location(file=f1, sheet=s1, range=c) for c in o.cells1[:10]]
                + [Location(file=f2, sheet=s2, range=c) for c in o.cells2[:10]],
                description=f"{o.n_shared} high-precision values occur "
                f"in both {o.block1} and {o.block2} "
                f"(about {o.expected_by_chance:.2g} expected by chance).",
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values={"n_shared": o.n_shared, "expected_by_chance": o.expected_by_chance},
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "Common calibration constants or detection limits",
                    "Chance coincidence at this precision",
                ],
                recommended_action="Inspect the shared cells in context.",
                severity="minor",
                confidence="low" if o.n_shared < 5 else "moderate",
                engine_result_ids=[rid],
            )
        )

    ident_groups: dict[tuple[str, str], list[dup.IdentifierIssue]] = {}
    for i in out.identifier_issues:
        ident_groups.setdefault((i.block_id, i.kind), []).append(i)
    for (block_id, kind), items in ident_groups.items():
        first = items[0]
        sev = {"duplicate_id": "minor", "renamed_sample": "moderate", "duplicate_record": "minor"}[
            kind
        ]
        status = "discrepancy" if kind == "renamed_sample" else "review"
        structural = len(items) >= 20
        if structural:
            status, sev = "review", "minor"
        title = {
            "duplicate_id": "Duplicate sample identifier",
            "renamed_sample": "Identical record under two sample identifiers",
            "duplicate_record": "Duplicate record",
        }[kind]
        if len(items) > 1:
            title = f"{len(items)} x {title.lower()}"
        worst_chance = max((i.expected_by_chance or 0) for i in items)
        locs = [
            Location(file=i.file, sheet=i.sheet, range=c) for i in items[:10] for c in i.cells[:2]
        ]
        desc = "; ".join(
            i.detail + (f" (labels: {', '.join(i.labels)})" if any(i.labels) else "")
            for i in items[:5]
        )
        if len(items) > 5:
            desc += f"; and {len(items) - 5} more in {block_id}"
        if structural:
            desc += (
                ". The number of repeats suggests table structure (for example gene symbols "
                "shared by several isoforms, or pair tables listing both directions) rather "
                "than individual data entry."
            )
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="DATA",
                detector="identifier",
                status=status,
                title=title,
                locations=locs,
                description=desc,
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values={
                            "n_issues": len(items),
                            "n_cells": sum(len(i.cells) for i in items),
                            "expected_by_chance_max": worst_chance,
                        },
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "Technical replicate entered twice",
                    "Relabelling during curation",
                    "Chance coincidence of low-precision values",
                    "Identifier shared by several features (isoforms, pair tables)",
                ],
                recommended_action="Ask which record is correct and whether the sample count "
                "in the methods is affected.",
                severity=sev,
                confidence="moderate" if worst_chance > 0.01 or structural else "high",
                engine_result_ids=[rid],
            )
        )
        _ = first
    return findings


def _affine_finding(
    m: dup.AffineMatch, by_vid, rid: str, ids: _Ids, out: dup.DuplicationOutput
) -> Finding:
    v1, v2 = by_vid[m.vid1], by_vid[m.vid2]
    flip = m.a < 0
    return Finding(
        finding_id=ids.next(),
        module="DATA",
        detector="affine",
        status="consistent" if m.explained_by else "discrepancy",
        title=("Sign-flipped" if flip else "Linearly rescaled") + " copy of another vector",
        locations=[
            Location(file=v1.file, sheet=v1.sheet, range=v1.full_range),
            Location(file=v2.file, sheet=v2.sheet, range=v2.full_range),
        ],
        description=f"{v2.describe} = {m.a:.6g} * ({v1.describe}) + {m.b:.6g} "
        f"for all {m.length} values, exact to stored precision "
        f"(max residual {m.max_residual:.3g}, tolerance {m.tolerance:.3g}, R^2 = {m.r2:.6f})"
        + (f". Explained by: {m.explained_by}." if m.explained_by else "."),
        quantitative_evidence=[
            QuantitativeEvidence(
                values={
                    "a": m.a,
                    "b": m.b,
                    "r2": m.r2,
                    "max_residual": m.max_residual,
                    "tolerance": m.tolerance,
                    "length": m.length,
                    "affine_fits": out.n_affine_fits,
                },
                engine_result_id=rid,
            )
        ],
        alternative_explanations=[
            "Documented normalization or unit conversion of the same measurements",
            "Calibration curve applied to one copy of the data",
        ],
        recommended_action="Check whether the methods describe this transformation "
        "and whether both columns are presented as independent measurements.",
        severity="informational" if m.explained_by else ("major" if m.length >= 12 else "moderate"),
        confidence="high",
        engine_result_ids=[rid],
    )


def _affine_group_finding(
    group: list[dup.AffineMatch],
    b1: str,
    b2: str,
    by_vid,
    rid: str,
    ids: _Ids,
    out: dup.DuplicationOutput,
) -> Finding:
    explained = next((m.explained_by for m in group if m.explained_by), None)
    locs: list[Location] = []
    lines: list[str] = []
    for m in group[:10]:
        v1, v2 = by_vid[m.vid1], by_vid[m.vid2]
        locs.append(Location(file=v1.file, sheet=v1.sheet, range=v1.full_range))
        locs.append(Location(file=v2.file, sheet=v2.sheet, range=v2.full_range))
        lines.append(
            f"{v2.sheet}!{v2.full_range} = {m.a:.4g} * {v1.sheet}!{v1.full_range} + {m.b:.4g}"
        )
    same = b1 == b2
    return Finding(
        finding_id=ids.next(),
        module="DATA",
        detector="affine",
        status="consistent" if explained else "discrepancy",
        title=f"{len(group)} linearly rescaled vector pairs "
        + ("within one block" if same else "between two blocks"),
        locations=locs,
        description=f"{len(group)} vector pairs between {b1} and {b2} are exact affine copies "
        f"(longest {group[0].length} values). First {len(lines)}: "
        + "; ".join(lines)
        + (f". Explained by: {explained}." if explained else "."),
        quantitative_evidence=[
            QuantitativeEvidence(
                values={
                    "n_pairs": len(group),
                    "max_length": group[0].length,
                    "affine_fits": out.n_affine_fits,
                },
                engine_result_id=rid,
            )
        ],
        alternative_explanations=[
            "Whole table normalized or unit-converted and exported twice",
            "Derived table that the methods describe as computed from the raw one",
        ],
        recommended_action="Establish which block is the raw measurement and whether the other is "
        "presented as independent.",
        severity="informational" if explained else "major",
        confidence="high",
        engine_result_ids=[rid],
    )


def _relationship_findings(out: rel.RelationshipsOutput, rid: str, ids: _Ids) -> list[Finding]:
    findings: list[Finding] = []
    for d in out.derived:
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="DATA",
                detector="derived",
                status="review",
                title=f"Column {d.range.split(':')[0].rstrip('0123456789')} equals "
                f"{d.relation} without a formula",
                locations=[Location(file=d.file, sheet=d.sheet, range=d.range)],
                description=f"{d.file} / {d.sheet} / {d.range}"
                + (f" ('{d.header}')" if d.header else "")
                + f" is reproduced exactly (to {d.tolerance:.2g}) by {d.relation} "
                f"over all {d.n_rows} rows, "
                f"including {d.n_holdout} held-out rows not used to choose the relation.",
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values={
                            "relation": d.relation,
                            "max_abs_error": d.max_abs_error,
                            "n_rows": d.n_rows,
                            "n_holdout": d.n_holdout,
                            **d.params,
                        },
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "Documented derived variable exported without its formula",
                    "Values pasted from a calculation elsewhere",
                ],
                recommended_action="Check whether the methods describe this column as "
                "computed or as independently measured.",
                severity="minor",
                confidence="high",
                engine_result_ids=[rid],
            )
        )
    by_group: dict[tuple[str, str], list[rel.StaleCachedValue]] = {}
    for s in out.stale:
        by_group.setdefault((s.file, s.sheet), []).append(s)
    for (f, sh), items in by_group.items():
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="DATA",
                detector="stale",
                status="discrepancy",
                title=f"{len(items)} formula cell(s) whose stored value differs from "
                "the formula result",
                locations=[Location(file=f, sheet=sh, range=s.cell) for s in items[:20]],
                description="; ".join(
                    f"{s.cell} {s.formula} stored {s.cached!r} recomputed {s.recomputed!r}"
                    for s in items[:10]
                ),
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values={
                            "n_stale": len(items),
                            "max_abs_diff": max((s.abs_diff or 0) for s in items),
                        },
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "Manual calculation mode left values un-recalculated after edits",
                    "Function evaluated differently by the recalculation engine",
                ],
                recommended_action="Recalculate the workbook and compare the presented "
                "values with the recomputed ones.",
                severity="moderate",
                confidence="high",
                engine_result_ids=[rid],
            )
        )
    for f, info in out.recalculation.items():
        if info.get("status") == "recalculation_failed":
            findings.append(
                Finding(
                    finding_id=ids.next(),
                    module="DATA",
                    detector="stale",
                    status="unassessable",
                    title=f"Formulas in {f} could not be recalculated",
                    locations=[Location(file=f)],
                    description=info.get("reason", ""),
                    severity="informational",
                    confidence="confirmed",
                    engine_result_ids=[rid],
                )
            )
    return findings


def block_ranges(table: CellTable) -> dict[str, tuple[int, int, int, int]]:
    return {b.block_id: parse_range(b.range) for b in table.blocks}


def _per_value_decimals(table: CellTable, vectors: list[NumericVector]) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    for v in vectors:
        if v.orientation != "col":
            continue
        sc = table.sheet(v.file, v.sheet)
        out[v.vid] = [sc.decimals.get((r, v.index), 0) for r in v.positions]
    return out


def _randomness_findings(
    out: rng.RandomnessOutput, vectors: list[NumericVector], rid: str, ids: _Ids
) -> list[Finding]:
    findings: list[Finding] = []
    by_vid = {v.vid: v for v in vectors}
    multiplicity = {"vectors_screened": out.n_vectors}

    # screens: one review finding per block, F1 at most
    by_block: dict[str, list[rng.Screen]] = {}
    for s in out.screens:
        by_block.setdefault(by_vid[s.vid].block_id, []).append(s)
    for screens in by_block.values():
        flags = sorted({f for s in screens for f in s.flags})
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="RNG",
                detector="rng_screen",
                status="review",
                code="F1",
                title=f"Distribution or precision pattern in {len(screens)} column(s): "
                f"{', '.join(flags)}",
                locations=[
                    Location(
                        file=by_vid[s.vid].file,
                        sheet=by_vid[s.vid].sheet,
                        range=by_vid[s.vid].full_range,
                    )
                    for s in screens[:10]
                ],
                description="; ".join(
                    f"{by_vid[s.vid].full_range}"
                    + (f" '{by_vid[s.vid].label}'" if by_vid[s.vid].label else "")
                    + f": n={s.n}, best family {s.best_family} (KS p={s.best_ks_p:.3g}), "
                    f"{s.full_precision_fraction:.0%} full-precision values, flags {s.flags}"
                    for s in screens[:6]
                ),
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values={
                            "n_columns": len(screens),
                            "flags": ", ".join(flags),
                            **multiplicity,
                        },
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "Computed or normalized values exported at full floating-point precision",
                    "Instrument output with more digits than the measurement resolution",
                    "Mixed sources or units in one column",
                ],
                recommended_action="Check whether the column is described as a direct measurement "
                "and what precision the instrument reports.",
                severity="informational",
                confidence="moderate",
                engine_result_ids=[rid],
            )
        )

    # exact targets: per block; SD hits or several mean hits raise to F2
    et_by_block: dict[str, list[rng.ExactTarget]] = {}
    for e in out.exact_targets:
        et_by_block.setdefault(by_vid[e.vid].block_id, []).append(e)
    for hits in et_by_block.values():
        strong = sum(1 for e in hits if e.statistic != "mean") + (1 if len(hits) >= 3 else 0)
        code = "F2" if strong else "F1"
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="RNG",
                detector="exact_target",
                status="discrepancy" if code == "F2" else "review",
                code=code,
                title=f"{len(hits)} summary statistic(s) equal a simple target value to "
                f"{min(15, 12)} or more decimals",
                locations=[
                    Location(
                        file=by_vid[e.vid].file,
                        sheet=by_vid[e.vid].sheet,
                        range=by_vid[e.vid].full_range,
                    )
                    for e in hits[:10]
                ],
                description="; ".join(
                    f"{by_vid[e.vid].full_range}"
                    + (f" '{by_vid[e.vid].label}'" if by_vid[e.vid].label else "")
                    + f": {e.statistic} = {e.value!r} (target {e.target:g}, n={e.n}, "
                    f"data decimals {e.data_decimals}, chance {e.chance:.2g})"
                    for e in hits[:8]
                ),
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values={
                            "n_hits": len(hits),
                            "n_sd_hits": sum(1 for e in hits if e.statistic != "mean"),
                            "min_chance": min(e.chance for e in hits),
                            **multiplicity,
                        },
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "Data standardized or normalized to a target mean/SD as documented in the "
                    "methods",
                    "Values constructed for a simulation or a worked example",
                    "Coincidence for means of coarsely rounded data",
                ],
                recommended_action="Ask whether the block was generated, standardized or rescaled; "
                "request the raw instrument output.",
                severity="moderate" if code == "F2" else "minor",
                confidence="high" if any(e.statistic != "mean" for e in hits) else "moderate",
                engine_result_ids=[rid],
            )
        )

    for m in out.standardized:
        v1, v2 = by_vid[m.vid1], by_vid[m.vid2]
        code = "F3" if m.length >= 12 else "F2"
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="RNG",
                detector="standardized_reuse",
                status="discrepancy",
                code=code,
                title="Same standardized sequence under different statistics "
                f"({m.kind.replace('_', ' ')})",
                locations=[
                    Location(file=v1.file, sheet=v1.sheet, range=v1.full_range),
                    Location(file=v2.file, sheet=v2.sheet, range=v2.full_range),
                ],
                description="After centering and scaling"
                + (" and sorting" if "sorted" in m.kind else "")
                + (" and sign reversal" if "flipped" in m.kind else "")
                + f", {v1.describe} (mean {m.mean1:.4g}, SD {m.sd1:.4g}) and {v2.describe} "
                f"(mean {m.mean2:.4g}, SD {m.sd2:.4g}) are the same {m.length}-value sequence "
                f"(max z difference {m.max_z_diff:.2g}).",
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values={
                            "length": m.length,
                            "kind": m.kind,
                            "max_z_diff": m.max_z_diff,
                            "mean1": m.mean1,
                            "sd1": m.sd1,
                            "mean2": m.mean2,
                            "sd2": m.sd2,
                            **multiplicity,
                        },
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "Documented normalization of one group to another",
                    "Simulated or bootstrap data disclosed as such",
                ],
                recommended_action="Ask how each column was generated; identical standardized "
                "sequences do not arise from independent measurements.",
                severity="major" if code == "F3" else "moderate",
                confidence="high",
                engine_result_ids=[rid],
            )
        )

    seeds_by_vid: dict[int, list[rng.SeedMatch]] = {}
    for m in out.seeds:
        seeds_by_vid.setdefault(m.vid, []).append(m)
    n_blocks_matched = len({by_vid[vid].block_id for vid in seeds_by_vid})
    for vid, ms in seeds_by_vid.items():
        v = by_vid[vid]
        m = min(ms, key=lambda s: s.max_residual)
        code = "F4" if n_blocks_matched >= 2 else "F3"
        findings.append(
            Finding(
                finding_id=ids.next(),
                module="RNG",
                detector="seed_recovery",
                status="discrepancy",
                code=code,
                title=f"Values reproduced by {m.generator} with seed {m.seed}",
                locations=[Location(file=v.file, sheet=v.sheet, range=v.full_range)],
                description=f"{v.describe}: all {m.n} values equal {m.a:.6g} * draw + {m.b:.6g} "
                f"for {m.generator}, seed {m.seed}, to within {m.max_residual:.2g} "
                f"(tolerance {m.tolerance:.2g}). The transform was fitted on the first {m.n_fit} "
                f"values and validated on the remaining {m.n_holdout}. Search space: "
                f"{m.seeds_searched} seeds x {m.generators_searched} generators"
                + (f"; {len(ms)} seed hypotheses matched" if len(ms) > 1 else "")
                + (
                    f". {n_blocks_matched} blocks in this bundle match a generator."
                    if n_blocks_matched >= 2
                    else "."
                ),
                quantitative_evidence=[
                    QuantitativeEvidence(
                        values={
                            "generator": m.generator,
                            "seed": m.seed,
                            "a": m.a,
                            "b": m.b,
                            "n": m.n,
                            "max_residual": m.max_residual,
                            "tolerance": m.tolerance,
                            "seeds_searched": m.seeds_searched,
                            "generators_searched": m.generators_searched,
                            "blocks_matched": n_blocks_matched,
                        },
                        engine_result_id=rid,
                    )
                ],
                alternative_explanations=[
                    "Disclosed simulation, bootstrap or random initialization",
                    "Example or placeholder data left in the source file",
                ],
                recommended_action="Ask the authors whether this block is simulated; a seed match "
                "establishes a numerical relationship, not who generated the data or why.",
                severity="critical" if code == "F4" else "major",
                confidence="high",
                engine_result_ids=[rid],
            )
        )
    return findings
