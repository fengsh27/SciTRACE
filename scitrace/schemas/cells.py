"""Cell-level representation of workbooks and CSV files (long format, stored as parquet)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DType = Literal["number", "text", "bool", "date", "empty", "error"]


class CellRow(BaseModel):
    file: str
    sheet: str
    cell: str = Field(description="A1 address")
    row: int
    col: int
    value: float | str | bool | None = None
    dtype: DType
    formula: str | None = None
    cached_value: float | str | bool | None = None
    decimals: int | None = Field(default=None, description="Decimal digits in shortest repr")
    is_header: bool = False
    block_id: str | None = None


class Block(BaseModel):
    block_id: str
    file: str
    sheet: str
    range: str = Field(description="A1:B2 style")
    shape: tuple[int, int]
    header_row: int | None = None
    numeric_fraction: float
    id_columns: list[int] = Field(default_factory=list)


class CellTableMeta(BaseModel):
    parquet_path: str
    n_cells: int
    files: list[str]
    blocks: list[Block]
