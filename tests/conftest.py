"""Shared fixtures: a tiny synthetic bundle built on the fly (no binary files in the repo)."""

from __future__ import annotations

from pathlib import Path

import pytest


def make_pdf(path: Path, pages: int = 2, text: str = "Figure 1. Example caption.") -> None:
    import pymupdf

    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page()
        page.insert_text((72, 72), f"{text} Page {i + 1}.")
    doc.save(path)
    doc.close()


def make_workbook(path: Path, sheets: dict[str, list[list[float | str]]]) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    wb.save(path)


@pytest.fixture
def tiny_bundle(tmp_path: Path) -> Path:
    bundle = tmp_path / "bundle"
    (bundle / "source_data").mkdir(parents=True)
    (bundle / "supplementary").mkdir()
    make_pdf(bundle / "manuscript.pdf", pages=3)
    make_pdf(bundle / "supplementary" / "SI.pdf", pages=1, text="Supplementary Figure S1.")
    make_workbook(
        bundle / "source_data" / "Source_Data_Fig1.xlsx",
        {
            "Fig1a": [["group", "value"], ["ctrl", 1.0], ["ctrl", 1.2], ["treat", 2.1]],
            "Fig1b": [["x", "y"], [1, 2], [2, 4]],
        },
    )
    (bundle / "source_data" / "Fig2.csv").write_text("a,b\n1,2\n3,4\n")
    (bundle / "supplementary" / "FigS1.png").write_bytes(
        bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
            "0000000d49444154789c6360f8cfc00000030101002e7a42c50000000049454e44ae426082"
        )
    )
    (bundle / ".DS_Store").write_bytes(b"junk")
    return bundle


@pytest.fixture(autouse=True)
def _no_live_gateway(request, monkeypatch):
    """No unit test may reach the LLM gateway: configuration lookup always fails, except in
    tests marked ``gateway_config`` that exercise the lookup itself against a temp file."""
    if request.node.get_closest_marker("gateway_config"):
        return
    from scitrace import llm

    def refuse(cls, env_file=None):
        raise llm.LLMUnavailable("gateway disabled in tests")

    monkeypatch.setattr(llm.GatewayConfig, "from_env", classmethod(refuse))
