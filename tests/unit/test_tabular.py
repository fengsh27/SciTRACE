from __future__ import annotations

from pathlib import Path

from scitrace.ingest.tabular import CellTable, decimals_of, detect_blocks, load_sheet_cells
from tests.conftest import make_workbook


def test_decimals_of() -> None:
    assert decimals_of(1.25) == 2
    assert decimals_of(3.0) == 0
    assert decimals_of(7) == 0
    assert decimals_of(1e-7) == 7
    assert decimals_of(None, "0.120") == 3
    assert decimals_of(None, "1.5e-3") == 4
    assert decimals_of(True) is None


def test_workbook_cells_formulas_and_blocks(tmp_path: Path) -> None:
    path = tmp_path / "wb.xlsx"
    make_workbook(
        path,
        {
            "S1": [
                ["sample", "a", "b", "total"],
                ["s1", 1.5, 2.25, "=B2+C2"],
                ["s2", 2.5, 3.25, "=B3+C3"],
                ["s3", 3.5, 4.25, "=B4+C4"],
                ["s4", 4.5, 5.25, "=B5+C5"],
                ["s5", "NA", 6.25, "=B6+C6"],
            ]
        },
    )
    [sc] = load_sheet_cells(path, "wb.xlsx")
    assert sc.numeric[(2, 2)] == 1.5
    assert sc.decimals[(3, 3)] == 2
    assert (6, 2) not in sc.numeric  # NA is a missing marker, not text
    assert sc.formulas[(2, 4)] == "=B2+C2"
    assert sc.cached[(2, 4)] is None  # openpyxl writes no cached values
    blocks = detect_blocks(sc)
    assert len(blocks) == 1
    b = blocks[0]
    assert b.range == "B2:C6"
    assert b.header_row == 1
    assert 1 in b.id_columns  # text label column to the left
    table = CellTable(sheets=[sc], blocks=blocks)
    assert table.header_for(b, 2) == "a"
    df = table.to_dataframe()
    assert set(df.columns) >= {"file", "sheet", "cell", "value", "dtype", "formula", "block_id"}
    assert (df.dtype == "number").sum() == 9


def test_csv_with_percent_and_thousands(tmp_path: Path) -> None:
    p = tmp_path / "d.csv"
    p.write_text('id,x,y\nA,1,250\nB,2,"1,250"\nC,3,12.5%\nD,4,n/a\n')
    [sc] = load_sheet_cells(p, "d.csv")
    assert sc.numeric[(3, 3)] == 1250.0
    assert sc.numeric[(4, 3)] == 0.125
    assert (5, 3) not in sc.numeric and (5, 3) not in sc.text


def test_two_blocks_separated_by_gap(tmp_path: Path) -> None:
    path = tmp_path / "wb.xlsx"
    rows = [
        ["h1", "h2"],
        [1.1, 2.1],
        [1.2, 2.2],
        [1.3, 2.3],
        [],
        [],
        [],
        ["k1", "k2"],
        [5.1, 6.1],
        [5.2, 6.2],
        [5.3, 6.3],
    ]
    make_workbook(path, {"S": rows})
    [sc] = load_sheet_cells(path)
    blocks = detect_blocks(sc)
    assert [b.range for b in blocks] == ["A2:B4", "A9:B11"]
    assert blocks[1].header_row == 8
