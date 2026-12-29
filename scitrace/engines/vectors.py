"""Numeric vectors (block columns and rows) with their cell coordinates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

from scitrace.ingest.tabular import CellTable, a1, a1_range, parse_range
from scitrace.schemas.cells import Block

Orientation = Literal["col", "row"]


@dataclass(frozen=True)
class NumericVector:
    vid: int
    file: str
    sheet: str
    block_id: str
    orientation: Orientation
    index: int  # column number for 'col', row number for 'row'
    positions: tuple[int, ...]  # row numbers for 'col', column numbers for 'row'
    values: np.ndarray
    decimals: int
    label: str | None
    is_id_like: bool = False
    has_formulas: bool = False

    def __len__(self) -> int:
        return len(self.values)

    def cell(self, i: int) -> str:
        return (
            a1(self.positions[i], self.index)
            if self.orientation == "col"
            else a1(self.index, self.positions[i])
        )

    def range(self, start: int, end: int) -> str:
        """A1 range covering positions start..end (inclusive)."""
        if self.orientation == "col":
            return a1_range(self.positions[start], self.index, self.positions[end], self.index)
        return a1_range(self.index, self.positions[start], self.index, self.positions[end])

    @property
    def full_range(self) -> str:
        return self.range(0, len(self) - 1)

    @property
    def describe(self) -> str:
        lab = f" '{self.label}'" if self.label else ""
        return f"{self.file} / {self.sheet} / {self.full_range}{lab}"


def extract_vectors(
    table: CellTable, *, min_length: int = 5, max_rows_for_row_vectors: int = 500
) -> list[NumericVector]:
    """Column vectors for every block; row vectors only for blocks of at most
    ``max_rows_for_row_vectors`` rows. In tall tables rows are features (genes, peptides) and
    row-level duplication is covered by the identifier engine's record hash in linear time."""
    vectors: list[NumericVector] = []
    vid = 0
    for block in table.blocks:
        sc = table.sheet(block.file, block.sheet)
        r1, c1, r2, c2 = parse_range(block.range)
        want_rows = (r2 - r1 + 1) <= max_rows_for_row_vectors
        for c in range(c1, c2 + 1):
            rows = [r for r in range(r1, r2 + 1) if (r, c) in sc.numeric]
            if len(rows) < min_length:
                continue
            vectors.append(_vector(vid, block, sc, "col", c, rows, table.header_for(block, c)))
            vid += 1
        for r in range(r1, r2 + 1) if want_rows else []:
            cols = [
                c for c in range(c1, c2 + 1) if (r, c) in sc.numeric and c not in block.id_columns
            ]
            if len(cols) < min_length:
                continue
            label = sc.text.get((r, c1 - 1)) if c1 > 1 else None
            vectors.append(_vector(vid, block, sc, "row", r, cols, label))
            vid += 1
    return vectors


def _vector(
    vid, block: Block, sc, orientation: Orientation, index: int, positions: list[int], label
):
    if orientation == "col":
        keys = [(p, index) for p in positions]
    else:
        keys = [(index, p) for p in positions]
    values = np.array([sc.numeric[k] for k in keys], dtype=float)
    decimals = max((sc.decimals.get(k, 0) for k in keys), default=0)
    is_id = orientation == "col" and index in block.id_columns
    has_formulas = any(k in sc.formulas for k in keys)
    return NumericVector(
        vid=vid,
        file=block.file,
        sheet=block.sheet,
        block_id=block.block_id,
        orientation=orientation,
        index=index,
        positions=tuple(positions),
        values=values,
        decimals=decimals,
        label=label,
        is_id_like=is_id,
        has_formulas=has_formulas,
    )
