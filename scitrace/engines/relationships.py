"""Mathematical relationships engine (plan 4.4, formula-derived data; design doc 4.3).

Three parts:
1. Formula dependency graph from the stored formulas (openpyxl tokenizer), with per-column
   classification raw / formula / mixed.
2. Recalculation of formula cells with the pure-Python ``formulas`` package and comparison with
   the cached values stored in the file (stale cached values).
3. Inference of undeclared derived columns from values alone, with held-out validation.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from itertools import combinations, permutations
from pathlib import Path
from typing import Any

import numpy as np
from openpyxl.formula import Tokenizer
from openpyxl.utils import get_column_letter

from scitrace.config import RelationshipsConfig
from scitrace.ingest.tabular import CellTable, SheetCells, a1, a1_range, parse_range
from scitrace.schemas.cells import Block

ENGINE = "relationships"
VERSION = "0.1"
_REF_RE = re.compile(
    r"(?:(?P<sheet>'[^']+'|[A-Za-z0-9_.]+)!)?\$?(?P<col>[A-Z]{1,3})\$?(?P<row>\d+)"
)


@dataclass
class ColumnClass:
    file: str
    sheet: str
    col: int
    range: str
    header: str | None
    klass: str  # raw | formula | mixed
    n_numeric: int
    n_formula: int
    patterns: list[str]
    references: list[str]


@dataclass
class StaleCachedValue:
    file: str
    sheet: str
    cell: str
    formula: str
    cached: Any
    recomputed: Any
    abs_diff: float | None


@dataclass
class DerivedColumn:
    file: str
    sheet: str
    block_id: str
    col: int
    range: str
    header: str | None
    relation: str
    sources: list[str]
    source_cols: list[int]
    params: dict[str, float]
    n_rows: int
    n_holdout: int
    max_abs_error: float
    tolerance: float


@dataclass
class RelationshipsOutput:
    columns: list[ColumnClass] = field(default_factory=list)
    stale: list[StaleCachedValue] = field(default_factory=list)
    recalculation: dict[str, Any] = field(default_factory=dict)
    derived: list[DerivedColumn] = field(default_factory=list)
    n_candidate_fits: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "columns": [asdict(c) for c in self.columns],
            "stale": [asdict(s) for s in self.stale],
            "recalculation": self.recalculation,
            "derived": [asdict(d) for d in self.derived],
            "n_candidate_fits": self.n_candidate_fits,
        }

    def derived_column_keys(self) -> set[tuple[str, str, int]]:
        keys = {(c.file, c.sheet, c.col) for c in self.columns if c.klass in ("formula", "mixed")}
        keys |= {(d.file, d.sheet, d.col) for d in self.derived}
        return keys


# -- 1. formula graph -----------------------------------------------------------------


def formula_references(formula: str) -> list[str]:
    refs: list[str] = []
    try:
        for tok in Tokenizer(formula).items:
            if tok.type == "OPERAND" and tok.subtype == "RANGE":
                refs.append(tok.value)
    except Exception:  # noqa: BLE001 - unparsable formula: fall back to regex
        refs = [m.group(0) for m in _REF_RE.finditer(formula)]
    return refs


def formula_pattern(formula: str) -> str:
    """Replace row numbers with '#' so =A2+B2 and =A3+B3 share a pattern."""
    return re.sub(r"(?<=[A-Z])\$?\d+", "#", formula)


def classify_columns(table: CellTable) -> list[ColumnClass]:
    out: list[ColumnClass] = []
    for block in table.blocks:
        sc = table.sheet(block.file, block.sheet)
        r1, c1, r2, c2 = parse_range(block.range)
        for c in range(c1, c2 + 1):
            keys = [(r, c) for r in range(r1, r2 + 1)]
            n_num = sum(1 for k in keys if k in sc.numeric)
            formulas = [sc.formulas[k] for k in keys if k in sc.formulas]
            if n_num == 0:
                continue
            frac = len(formulas) / n_num
            klass = "raw" if frac < 0.1 else ("formula" if frac > 0.9 else "mixed")
            patterns = sorted({formula_pattern(f) for f in formulas})
            refs = sorted({r for f in formulas for r in formula_references(f)})
            out.append(
                ColumnClass(
                    file=block.file,
                    sheet=block.sheet,
                    col=c,
                    range=a1_range(r1, c, r2, c),
                    header=table.header_for(block, c),
                    klass=klass,
                    n_numeric=n_num,
                    n_formula=len(formulas),
                    patterns=patterns[:10],
                    references=refs[:20],
                )
            )
    return out


# -- 2. recalculation -----------------------------------------------------------------


def recalculate(
    path: Path | str, sheets: list[SheetCells], *, rel_tol: float = 1e-9, abs_tol: float = 1e-9
) -> tuple[list[StaleCachedValue], dict[str, Any]]:
    """Recompute every formula cell with ``formulas`` and compare with the cached value."""
    path = Path(path)
    formula_cells = [(sc, k) for sc in sheets for k in sc.formulas]
    info: dict[str, Any] = {
        "file": sheets[0].file if sheets else str(path),
        "n_formula_cells": len(formula_cells),
    }
    if not formula_cells:
        info["status"] = "no_formulas"
        return [], info
    if all(sc.cached.get(k) is None for sc, k in formula_cells):
        info["status"] = "no_cached_values"
        info["reason"] = (
            "file was saved without calculated values (non-Excel writer); "
            "stale check not applicable"
        )
        return [], info
    try:
        import os

        os.environ.setdefault("TQDM_DISABLE", "1")
        import formulas

        model = formulas.ExcelModel().loads(str(path)).finish()
        solution = model.calculate()
    except Exception as exc:  # noqa: BLE001
        info["status"] = "recalculation_failed"
        info["reason"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        return [], info

    computed: dict[tuple[str, str], Any] = {}
    fname = path.name.upper()
    for key, rng in solution.items():
        m = re.match(r"^'?\[(?P<book>[^\]]+)\](?P<sheet>[^'!]+)'?!(?P<ref>.+)$", str(key))
        if not m or m.group("book").upper() != fname:
            continue
        ref = m.group("ref")
        if ":" in ref:
            continue
        try:
            value = np.asarray(rng.value).ravel()[0]
        except Exception:  # noqa: BLE001
            continue
        computed[(m.group("sheet").upper(), ref.replace("$", ""))] = value

    stale: list[StaleCachedValue] = []
    n_compared = 0
    for sc, (r, c) in formula_cells:
        cached = sc.cached.get((r, c))
        if cached is None:
            continue
        comp = computed.get((sc.sheet.upper(), a1(r, c)))
        if comp is None:
            continue
        n_compared += 1
        try:
            cv, rv = float(cached), float(comp)
        except (TypeError, ValueError):
            if str(cached) != str(comp):
                stale.append(
                    StaleCachedValue(
                        sc.file, sc.sheet, a1(r, c), sc.formulas[(r, c)], cached, _plain(comp), None
                    )
                )
            continue
        if not (math.isfinite(cv) and math.isfinite(rv)):
            continue
        if not math.isclose(cv, rv, rel_tol=rel_tol, abs_tol=abs_tol):
            stale.append(
                StaleCachedValue(
                    sc.file, sc.sheet, a1(r, c), sc.formulas[(r, c)], cv, rv, abs(cv - rv)
                )
            )
    info["status"] = "ok"
    info["n_compared"] = n_compared
    info["n_stale"] = len(stale)
    return stale, info


def _plain(v: Any) -> Any:
    if isinstance(v, np.generic):
        return v.item()
    return v if isinstance(v, int | float | str | bool) or v is None else str(v)


# -- 3. derived-column inference ------------------------------------------------------


def _round_sig(x: float, sig: int) -> float:
    if x == 0 or not math.isfinite(x):
        return x
    return round(x, sig - int(math.floor(math.log10(abs(x)))) - 1)


def _column_values(sc: SheetCells, rows: list[int], c: int) -> np.ndarray | None:
    vals = [sc.numeric.get((r, c)) for r in rows]
    if any(v is None for v in vals):
        return None
    return np.array(vals, dtype=float)


def infer_derived_columns(
    table: CellTable,
    cfg: RelationshipsConfig,
    *,
    formula_columns: set[tuple[str, str, int]] | None = None,
    seed: int = 0,
) -> tuple[list[DerivedColumn], int]:
    """For each numeric column, test simple relations to other columns of the same block.

    Fits on a random 70 % of rows and requires exact agreement (to stored precision) on the
    held-out 30 %, then on every row. The right-most column of a relation is the derived one.
    Single-source relations (y = k x + b) are left to the duplication engine's affine detector.
    """
    formula_columns = formula_columns or set()
    rng = np.random.default_rng(seed)
    derived: list[DerivedColumn] = []
    n_fits = 0
    for block in table.blocks:
        sc = table.sheet(block.file, block.sheet)
        r1, c1, r2, c2 = parse_range(block.range)
        rows = list(range(r1, r2 + 1))
        if len(rows) < 6:
            continue
        cols = [
            c
            for c in range(c1, c2 + 1)
            if c not in block.id_columns and (block.file, block.sheet, c) not in formula_columns
        ]
        data: dict[int, np.ndarray] = {}
        for c in cols:
            v = _column_values(sc, rows, c)
            if v is not None and len(np.unique(np.round(v, 9))) >= 3:
                data[c] = v
        decimals = {c: max((sc.decimals.get((r, c), 0) for r in rows), default=0) for c in data}
        n = len(rows)
        n_hold = max(2, int(round(cfg.holdout_fraction * n)))
        perm = rng.permutation(n)
        hold, fit = perm[:n_hold], perm[n_hold:]
        used_as_source: set[int] = set()
        for target in sorted(data, reverse=True):
            if target in used_as_source:
                continue
            y = data[target]
            tol = 0.5 * 10.0 ** (-decimals[target]) + 1e-9
            others = [
                c
                for c in data
                if c != target and c not in {d.col for d in derived if d.block_id == block.block_id}
            ]
            best: tuple[str, list[int], dict[str, float], np.ndarray] | None = None
            for cand in _candidates(others, data, fit, y, cfg.max_coefficient_sig_digits):
                n_fits += 1
                relation, srcs, params, pred = cand
                if np.all(np.abs(pred[hold] - y[hold]) <= tol) and np.all(np.abs(pred - y) <= tol):
                    best = cand
                    break
            if best is None:
                continue
            relation, srcs, params, pred = best
            used_as_source.update(srcs)
            derived.append(
                DerivedColumn(
                    file=block.file,
                    sheet=block.sheet,
                    block_id=block.block_id,
                    col=target,
                    range=a1_range(r1, target, r2, target),
                    header=table.header_for(block, target),
                    relation=relation,
                    sources=[get_column_letter(s) for s in srcs],
                    source_cols=srcs,
                    params=params,
                    n_rows=n,
                    n_holdout=n_hold,
                    max_abs_error=float(np.max(np.abs(pred - y))),
                    tolerance=tol,
                )
            )
    return derived, n_fits


def _candidates(
    others: list[int], data: dict[int, np.ndarray], fit: np.ndarray, y: np.ndarray, sig: int
):
    """Yield (relation, source_cols, params, prediction) from simplest to most flexible."""
    L = get_column_letter
    with np.errstate(divide="ignore", invalid="ignore"):
        for a, b in combinations(others, 2):
            A, B = data[a], data[b]
            yield f"{L(a)} + {L(b)}", [a, b], {}, A + B
        for a, b in permutations(others, 2):
            A, B = data[a], data[b]
            yield f"{L(a)} - {L(b)}", [a, b], {}, A - B
        for a, b in permutations(others, 2):
            A, B = data[a], data[b]
            if np.all(B != 0):
                yield f"{L(a)} / {L(b)}", [a, b], {}, A / B
                yield f"({L(a)} - {L(b)}) / {L(b)}", [a, b], {}, (A - B) / B
        for a, b in combinations(others, 2):
            A, B = data[a], data[b]
            yield f"mean({L(a)}, {L(b)})", [a, b], {}, (A + B) / 2
            yield f"{L(a)} * {L(b)}", [a, b], {}, A * B
        for a, b, c in combinations(others, 3):
            A, B, C = data[a], data[b], data[c]
            yield f"{L(a)} + {L(b)} + {L(c)}", [a, b, c], {}, A + B + C
            yield f"mean({L(a)}, {L(b)}, {L(c)})", [a, b, c], {}, (A + B + C) / 3
        for a, b in combinations(others, 2):
            A, B = data[a], data[b]
            X = np.column_stack([A[fit], B[fit], np.ones(len(fit))])
            try:
                coef, *_ = np.linalg.lstsq(X, y[fit], rcond=None)
            except np.linalg.LinAlgError:
                continue
            k1, k2, b0 = (_round_sig(float(v), sig) for v in coef)
            if not all(math.isfinite(v) for v in (k1, k2, b0)):
                continue
            # Both sources must matter; otherwise this is a single-source affine relation.
            if min(abs(k1), abs(k2)) < 1e-3 * max(abs(k1), abs(k2)):
                continue
            yield (
                f"{k1:g} * {L(a)} + {k2:g} * {L(b)} + {b0:g}",
                [a, b],
                {"k1": k1, "k2": k2, "b": b0},
                k1 * A + k2 * B + b0,
            )


# -- driver ---------------------------------------------------------------------------


def run_relationships(
    table: CellTable, files: dict[str, Path], cfg: RelationshipsConfig
) -> RelationshipsOutput:
    """``files`` maps the relative file name used in the table to its path on disk."""
    out = RelationshipsOutput()
    out.columns = classify_columns(table)
    recalc_info: dict[str, Any] = {}
    for rel, path in files.items():
        sheets = [sc for sc in table.sheets if sc.file == rel]
        if path.suffix.lower() not in (".xlsx", ".xlsm") or not sheets:
            continue
        stale, info = recalculate(path, sheets)
        out.stale.extend(stale)
        recalc_info[rel] = info
    out.recalculation = recalc_info
    formula_cols = {(c.file, c.sheet, c.col) for c in out.columns if c.klass != "raw"}
    out.derived, out.n_candidate_fits = infer_derived_columns(
        table, cfg, formula_columns=formula_cols
    )
    return out


def block_for(table: CellTable, file: str, sheet: str, col: int) -> Block | None:
    for b in table.blocks:
        if b.file == file and b.sheet == sheet:
            r1, c1, r2, c2 = parse_range(b.range)
            if c1 <= col <= c2:
                return b
    return None
