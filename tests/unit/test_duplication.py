from __future__ import annotations

import numpy as np
import pytest

from scitrace.config import DuplicationConfig
from scitrace.engines.duplication import run_duplication
from scitrace.engines.vectors import extract_vectors
from scitrace.ingest.tabular import CellTable, SheetCells, detect_blocks

CFG = DuplicationConfig()


def sheet_from_columns(
    name: str, columns: dict[str, list[float]], labels: list[str] | None = None
) -> SheetCells:
    sc = SheetCells(
        file="f.xlsx",
        sheet=name,
        n_rows=len(next(iter(columns.values()))) + 1,
        n_cols=len(columns) + 1,
    )
    sc.text[(1, 1)] = "sample"
    for j, (header, values) in enumerate(columns.items(), start=2):
        sc.text[(1, j)] = header
        for i, v in enumerate(values, start=2):
            sc.numeric[(i, j)] = float(v)
            sc.decimals[(i, j)] = 3
    n = len(next(iter(columns.values())))
    for i in range(n):
        sc.text[(i + 2, 1)] = labels[i] if labels else f"{name}_s{i + 1}"
    return sc


def table_of(*sheets: SheetCells) -> CellTable:
    return CellTable(sheets=list(sheets), blocks=[b for sc in sheets for b in detect_blocks(sc)])


def rand(n: int, seed: int) -> list[float]:
    return [round(x, 3) for x in np.random.default_rng(seed).normal(20, 5, n)]


def run(table: CellTable):
    vectors = extract_vectors(table, min_length=CFG.min_sequence_length)
    return run_duplication(table, vectors, CFG), vectors


def test_clean_random_data_has_no_matches() -> None:
    t = table_of(
        sheet_from_columns("A", {"x": rand(30, 1), "y": rand(30, 2)}),
        sheet_from_columns("B", {"x": rand(30, 3)}),
    )
    out, _ = run(t)
    assert not out.sequences and not out.reordered and not out.affine and not out.rare_overlaps
    assert not out.identifier_issues


def test_shared_sequence_is_localized_exactly() -> None:
    a, b = rand(30, 1), rand(30, 2)
    b[10:18] = a[3:11]  # 8 shared values
    t = table_of(sheet_from_columns("A", {"x": a}), sheet_from_columns("B", {"x": b}))
    out, vectors = run(t)
    assert len(out.sequences) == 1
    m = out.sequences[0]
    by = {v.vid: v for v in vectors}
    r1 = by[m.vid1].range(m.start1, m.start1 + m.length - 1)
    r2 = by[m.vid2].range(m.start2, m.start2 + m.length - 1)
    assert m.length == 8
    assert {r1, r2} == {"B5:B12", "B12:B19"}
    assert out.n_windows_indexed > 0 and out.n_pair_comparisons >= 1


def test_reordered_and_affine_and_flip() -> None:
    a = rand(20, 5)
    shuffled = list(np.random.default_rng(0).permutation(a))
    scaled = [round(2.5 * x + 1.0, 3) for x in a]
    flipped = [round(-x + 50, 3) for x in a]
    t = table_of(sheet_from_columns("A", {"x": a, "p": shuffled, "s": scaled, "f": flipped}))
    out, _ = run(t)
    assert len(out.reordered) == 1 and out.reordered[0].length == 20
    assert len(out.affine) >= 2
    params = {(round(m.a, 3), round(m.b, 3)) for m in out.affine}
    assert (2.5, 1.0) in params or (0.4, -0.4) in params
    assert any(m.a < 0 for m in out.affine)


def test_constant_and_id_like_columns_are_ignored() -> None:
    const = [1.0] * 30
    ids = list(range(1, 31))
    t = table_of(
        sheet_from_columns("A", {"c": const, "i": ids}),
        sheet_from_columns("B", {"c": const, "i": ids}),
    )
    out, _ = run(t)
    assert not out.sequences and not out.reordered and not out.affine


def test_identifier_issues() -> None:
    a, b, c = rand(12, 1), rand(12, 2), rand(12, 3)
    labels = [f"s{i}" for i in range(12)]
    labels[7] = "s2"  # duplicate id
    a[9], b[9], c[9] = a[4], b[4], c[4]  # identical record under a different label
    t = table_of(sheet_from_columns("A", {"a": a, "b": b, "c": c}, labels))
    out, _ = run(t)
    kinds = sorted(i.kind for i in out.identifier_issues)
    assert kinds == ["duplicate_id", "renamed_sample"]
    renamed = next(i for i in out.identifier_issues if i.kind == "renamed_sample")
    assert renamed.cells == ["B6:D6", "B11:D11"]


def test_formula_copy_is_marked_declared() -> None:
    a = rand(20, 1)
    sc1 = sheet_from_columns("A", {"x": a})
    sc2 = sheet_from_columns("B", {"x": a})
    for i in range(2, 22):
        sc2.formulas[(i, 2)] = f"=A!B{i}"
    t = table_of(sc1, sc2)
    out, _ = run(t)
    assert len(out.sequences) == 1 and out.sequences[0].declared_copy


@pytest.mark.parametrize("n", [5, 6])
def test_minimum_sequence_length(n: int) -> None:
    a, b = rand(30, 1), rand(30, 2)
    b[0:n] = a[20 : 20 + n]
    t = table_of(sheet_from_columns("A", {"x": a}), sheet_from_columns("B", {"x": b}))
    out, _ = run(t)
    assert [m.length for m in out.sequences] == [n]
