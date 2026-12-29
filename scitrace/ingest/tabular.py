"""Tabular ingestion: workbooks and CSV files to a cell-level table with numeric blocks.

Design doc 4.1. Every workbook is loaded twice with openpyxl (formulas, then cached values) and
joined on the cell address. Rectangular numeric blocks are the unit of analysis for the
duplication, relationship and randomness engines.
"""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from scipy import ndimage

from scitrace.schemas.cells import Block, CellTableMeta

WORKBOOK_EXT = {".xlsx", ".xlsm"}
CSV_EXT = {".csv", ".tsv", ".txt"}
MISSING_MARKERS = {"", "na", "n/a", "nan", "null", "none", "-", "--", ".", "nd", "n.d.", "#n/a"}
_NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


class TabularIngestError(RuntimeError):
    pass


def a1(row: int, col: int) -> str:
    return f"{get_column_letter(col)}{row}"


def a1_range(r1: int, c1: int, r2: int, c2: int) -> str:
    if (r1, c1) == (r2, c2):
        return a1(r1, c1)
    return f"{a1(r1, c1)}:{a1(r2, c2)}"


def decimals_of(value: Any, raw_text: str | None = None) -> int | None:
    """Decimal digits as written. For floats from xlsx, the shortest round-trip repr."""
    if raw_text is not None:
        txt = raw_text.strip().lower()
        if "e" in txt:
            mant, _, exp = txt.partition("e")
            d = len(mant.split(".")[1]) if "." in mant else 0
            return max(0, d - int(exp))
        return len(txt.split(".")[1]) if "." in txt else 0
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return 0
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        txt = repr(value)
        if "e" in txt:
            mant, _, exp = txt.partition("e")
            d = len(mant.split(".")[1]) if "." in mant else 0
            return max(0, d - int(exp))
        frac = txt.split(".")[1]
        return 0 if frac == "0" else len(frac)
    return None


def _coerce_text_number(txt: str) -> float | None:
    t = txt.strip().replace(",", "")
    if t.lower() in MISSING_MARKERS:
        return None
    if t.endswith("%") and _NUM_RE.match(t[:-1].strip()):
        return float(t[:-1]) / 100.0
    if _NUM_RE.match(t):
        return float(t)
    return None


@dataclass
class SheetCells:
    """Dense per-sheet view used by the engines: numeric grid plus per-cell metadata."""

    file: str
    sheet: str
    n_rows: int
    n_cols: int
    numeric: dict[tuple[int, int], float] = field(default_factory=dict)
    text: dict[tuple[int, int], str] = field(default_factory=dict)
    decimals: dict[tuple[int, int], int] = field(default_factory=dict)
    formulas: dict[tuple[int, int], str] = field(default_factory=dict)
    cached: dict[tuple[int, int], Any] = field(default_factory=dict)


def load_sheet_cells(path: Path | str, rel_path: str | None = None) -> list[SheetCells]:
    path = Path(path)
    rel = rel_path or path.name
    ext = path.suffix.lower()
    if ext in WORKBOOK_EXT:
        return _load_workbook(path, rel)
    if ext in CSV_EXT:
        return [_load_csv(path, rel)]
    if ext == ".xls":
        raise TabularIngestError(f"{rel}: legacy .xls is not supported; convert to .xlsx")
    raise TabularIngestError(f"{rel}: unsupported tabular format {ext}")


def _load_workbook(path: Path, rel: str) -> list[SheetCells]:
    wb_f = load_workbook(path, data_only=False, keep_links=False)
    wb_v = load_workbook(path, data_only=True, keep_links=False)
    sheets: list[SheetCells] = []
    try:
        for ws in wb_f.worksheets:
            ws_v = wb_v[ws.title]
            sc = SheetCells(file=rel, sheet=ws.title, n_rows=ws.max_row, n_cols=ws.max_column)
            for row in ws.iter_rows():
                for cell in row:
                    v = cell.value
                    if v is None:
                        continue
                    key = (cell.row, cell.column)
                    if isinstance(v, str) and v.startswith("="):
                        sc.formulas[key] = v
                        cv = ws_v.cell(row=cell.row, column=cell.column).value
                        sc.cached[key] = cv
                        v = cv
                        if v is None:
                            continue
                    if isinstance(v, bool):
                        sc.text[key] = str(v)
                    elif isinstance(v, int | float):
                        fv = float(v)
                        if math.isfinite(fv):
                            sc.numeric[key] = fv
                            d = decimals_of(v)
                            if d is not None:
                                sc.decimals[key] = d
                    elif isinstance(v, str):
                        num = _coerce_text_number(v)
                        if num is not None:
                            sc.numeric[key] = num
                            sc.decimals[key] = decimals_of(None, v) or 0
                        elif v.strip():
                            sc.text[key] = v
                    else:  # datetime and friends
                        sc.text[key] = str(v)
            sheets.append(sc)
    finally:
        wb_f.close()
        wb_v.close()
    return sheets


def _load_csv(path: Path, rel: str) -> SheetCells:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:20000], delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel_tab if path.suffix.lower() == ".tsv" else csv.excel
    rows = list(csv.reader(text.splitlines(), dialect))
    sc = SheetCells(
        file=rel, sheet="csv", n_rows=len(rows), n_cols=max((len(r) for r in rows), default=0)
    )
    for r, row in enumerate(rows, start=1):
        for c, txt in enumerate(row, start=1):
            if not txt.strip():
                continue
            num = _coerce_text_number(txt)
            if num is not None:
                sc.numeric[(r, c)] = num
                sc.decimals[(r, c)] = decimals_of(None, txt) or 0
            elif txt.strip().lower() not in MISSING_MARKERS:
                sc.text[(r, c)] = txt
    return sc


# -- block detection ------------------------------------------------------------------


def _is_arithmetic_sequence(values: np.ndarray) -> bool:
    if len(values) < 3:
        return False
    diffs = np.diff(values)
    return bool(
        np.allclose(diffs, diffs[0]) and diffs[0] != 0 and np.allclose(values, np.round(values))
    )


def detect_blocks(sc: SheetCells, *, min_cells: int = 4, gap: int = 1) -> list[Block]:
    """Connected components of numeric cells, tolerating ``gap`` blank rows or columns."""
    if not sc.numeric:
        return []
    rows = [r for r, _ in sc.numeric]
    cols = [c for _, c in sc.numeric]
    r0, r1, c0, c1 = min(rows), max(rows), min(cols), max(cols)
    grid = np.zeros((r1 - r0 + 1, c1 - c0 + 1), dtype=bool)
    for r, c in sc.numeric:
        grid[r - r0, c - c0] = True
    struct = np.ones((2 * gap + 1, 2 * gap + 1), dtype=bool)
    dilated = ndimage.binary_dilation(grid, structure=struct)
    labels, n = ndimage.label(dilated, structure=np.ones((3, 3), dtype=bool))
    blocks: list[Block] = []
    for k in range(1, n + 1):
        mask = (labels == k) & grid
        if mask.sum() < min_cells:
            continue
        rr, cc = np.nonzero(mask)
        br0, br1, bc0, bc1 = rr.min() + r0, rr.max() + r0, cc.min() + c0, cc.max() + c0
        area = (br1 - br0 + 1) * (bc1 - bc0 + 1)
        header_row = None
        if br0 > 1 and any((br0 - 1, c) in sc.text for c in range(bc0, bc1 + 1)):
            header_row = br0 - 1
        id_columns: list[int] = []
        for c in range(bc0, bc1 + 1):
            vals = np.array(
                [sc.numeric[(r, c)] for r in range(br0, br1 + 1) if (r, c) in sc.numeric]
            )
            if len(vals) >= 3 and _is_arithmetic_sequence(vals):
                id_columns.append(c)
        if bc0 > 1 and sum((r, bc0 - 1) in sc.text for r in range(br0, br1 + 1)) >= 0.8 * (
            br1 - br0 + 1
        ):
            id_columns.append(bc0 - 1)
        blocks.append(
            Block(
                block_id=f"{sc.file}::{sc.sheet}::{a1_range(br0, bc0, br1, bc1)}",
                file=sc.file,
                sheet=sc.sheet,
                range=a1_range(br0, bc0, br1, bc1),
                shape=(br1 - br0 + 1, bc1 - bc0 + 1),
                header_row=header_row,
                numeric_fraction=float(mask.sum() / area),
                id_columns=sorted(id_columns),
            )
        )
    blocks.sort(key=lambda b: b.range)
    return blocks


def parse_range(rng: str) -> tuple[int, int, int, int]:
    """'B2:D9' -> (2, 2, 9, 4) as (row1, col1, row2, col2)."""
    from openpyxl.utils.cell import range_boundaries

    c1, r1, c2, r2 = range_boundaries(rng)
    return r1, c1, r2, c2


# -- cell table -----------------------------------------------------------------------


@dataclass
class CellTable:
    sheets: list[SheetCells]
    blocks: list[Block]

    @classmethod
    def from_files(cls, files: list[tuple[Path, str]]) -> CellTable:
        sheets: list[SheetCells] = []
        for path, rel in files:
            sheets.extend(load_sheet_cells(path, rel))
        blocks = [b for sc in sheets for b in detect_blocks(sc)]
        return cls(sheets=sheets, blocks=blocks)

    def sheet(self, file: str, sheet: str) -> SheetCells:
        for sc in self.sheets:
            if sc.file == file and sc.sheet == sheet:
                return sc
        raise KeyError((file, sheet))

    def header_for(self, block: Block, col: int) -> str | None:
        if block.header_row is None:
            return None
        return self.sheet(block.file, block.sheet).text.get((block.header_row, col))

    def to_dataframe(self) -> pd.DataFrame:
        block_of: dict[tuple[str, str, int, int], str] = {}
        for b in self.blocks:
            r1, c1, r2, c2 = parse_range(b.range)
            for r in range(r1, r2 + 1):
                for c in range(c1, c2 + 1):
                    block_of[(b.file, b.sheet, r, c)] = b.block_id
        records: list[dict[str, Any]] = []
        for sc in self.sheets:
            keys = set(sc.numeric) | set(sc.text) | set(sc.formulas)
            for r, c in sorted(keys):
                if (r, c) in sc.numeric:
                    value: Any = sc.numeric[(r, c)]
                    dtype = "number"
                elif (r, c) in sc.text:
                    value = sc.text[(r, c)]
                    dtype = "text"
                else:
                    value = None
                    dtype = "empty"
                records.append(
                    {
                        "file": sc.file,
                        "sheet": sc.sheet,
                        "cell": a1(r, c),
                        "row": r,
                        "col": c,
                        "value": value,
                        "dtype": dtype,
                        "formula": sc.formulas.get((r, c)),
                        "cached_value": sc.cached.get((r, c)),
                        "decimals": sc.decimals.get((r, c)),
                        "is_header": any(
                            b.header_row == r and b.file == sc.file and b.sheet == sc.sheet
                            for b in self.blocks
                        ),
                        "block_id": block_of.get((sc.file, sc.sheet, r, c)),
                    }
                )
        df = pd.DataFrame.from_records(records)
        for col in ("value", "cached_value"):
            if col in df:
                df[col] = df[col].map(lambda v: None if v is None else str(v))
        return df

    def save(self, out_dir: Path | str) -> CellTableMeta:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        df = self.to_dataframe()
        parquet = out / "cells.parquet"
        df.to_parquet(parquet, index=False)
        meta = CellTableMeta(
            parquet_path=str(parquet),
            n_cells=len(df),
            files=sorted({sc.file for sc in self.sheets}),
            blocks=self.blocks,
        )
        (out / "blocks.json").write_text(meta.model_dump_json(indent=2))
        return meta
