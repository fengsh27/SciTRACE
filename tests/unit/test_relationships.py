from __future__ import annotations

from pathlib import Path

import numpy as np

from scitrace.bench.inject import _patch_cached_values
from scitrace.config import RelationshipsConfig
from scitrace.engines.relationships import (
    classify_columns,
    formula_pattern,
    formula_references,
    infer_derived_columns,
    recalculate,
    run_relationships,
)
from scitrace.ingest.tabular import CellTable, detect_blocks, load_sheet_cells
from tests.conftest import make_workbook

CFG = RelationshipsConfig()


def test_formula_helpers() -> None:
    assert formula_references("=SUM(B2:B9)+Sheet2!C3*2") == ["B2:B9", "Sheet2!C3"]
    assert formula_pattern("=B12+C12") == "=B#+C#"
    assert formula_pattern("=$B$2*D7") == "=$B#*D#"


def _table(path: Path) -> CellTable:
    sheets = load_sheet_cells(path, path.name)
    return CellTable(sheets=sheets, blocks=[b for sc in sheets for b in detect_blocks(sc)])


def test_classify_columns(tmp_path: Path) -> None:
    path = tmp_path / "wb.xlsx"
    rows = [["sample", "a", "b", "total"]] + [
        [f"s{i}", i + 0.5, 2 * i + 0.25, f"=B{i + 2}+C{i + 2}"] for i in range(8)
    ]
    make_workbook(path, {"S": rows})
    cols = classify_columns(_table(path))
    by_col = {c.col: c for c in cols}
    assert by_col[2].klass == "raw" and by_col[3].klass == "raw"
    # formula column has no cached values so it is not numeric; classification skips it
    assert 4 not in by_col


def test_derived_column_inference(tmp_path: Path) -> None:
    rng = np.random.default_rng(1)
    a = np.round(rng.normal(20, 4, 15), 2)
    b = np.round(rng.normal(10, 2, 15), 2)
    noise = np.round(rng.normal(5, 1, 15), 2)
    rows = [["sample", "a", "b", "c", "ratio", "sum"]]
    for i in range(15):
        rows.append(
            [f"s{i}", a[i], b[i], noise[i], round((a[i] - b[i]) / b[i], 4), round(a[i] + b[i], 2)]
        )
    path = tmp_path / "wb.xlsx"
    make_workbook(path, {"S": rows})
    derived, n_fits = infer_derived_columns(_table(path), CFG)
    rel = {d.header: d.relation for d in derived}
    assert rel == {"ratio": "(B - C) / C", "sum": "B + C"}
    assert all(d.n_holdout >= 2 for d in derived)
    assert n_fits > 0


def test_single_source_scaling_is_not_reported_as_derived(tmp_path: Path) -> None:
    a = np.round(np.random.default_rng(2).normal(20, 4, 15), 2)
    rows = [["sample", "a", "b", "scaled"]] + [
        [f"s{i}", a[i], round(a[i] * 0.37 + 2.2, 3), round(2.5 * a[i], 2)] for i in range(15)
    ]
    path = tmp_path / "wb.xlsx"
    make_workbook(path, {"S": rows})
    derived, _ = infer_derived_columns(_table(path), CFG)
    assert derived == []


def test_recalculation_detects_patched_stale_values(tmp_path: Path) -> None:
    path = tmp_path / "wb.xlsx"
    rows = [["sample", "a", "b", "sum"]] + [
        [f"s{i}", float(i), float(10 * i), f"=B{i + 2}+C{i + 2}"] for i in range(6)
    ]
    make_workbook(path, {"S": rows})
    sheets = load_sheet_cells(path, "wb.xlsx")
    stale, info = recalculate(path, sheets)
    assert info["status"] == "no_cached_values" and stale == []

    truth = {r: float(r - 2) + 10.0 * (r - 2) for r in range(2, 8)}
    truth[4] = 999.0  # stale cached value in D4
    _patch_cached_values(path, "S", 4, truth)
    sheets = load_sheet_cells(path, "wb.xlsx")
    assert sheets[0].cached[(4, 4)] == 999.0
    stale, info = recalculate(path, sheets)
    assert info["status"] == "ok" and info["n_compared"] == 6
    assert [s.cell for s in stale] == ["D4"]
    assert stale[0].recomputed == 22.0

    out = run_relationships(_table(path), {"wb.xlsx": path}, CFG)
    assert len(out.stale) == 1
    assert ("wb.xlsx", "S", 4) in out.derived_column_keys()
