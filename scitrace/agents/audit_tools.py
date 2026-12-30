"""Read-only tools for the verifier (design 2.2): list_files, list_sheets, peek_range,
get_caption, get_image, get_reference, get_citation_context, search_text, plus two independent
recomputations: compare_ranges and compare_panels. Nothing here writes or executes."""

from __future__ import annotations

import json
import re
from functools import cached_property
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from scitrace.ingest.tabular import a1, parse_range
from scitrace.schemas.document import Document
from scitrace.schemas.manifest import Manifest

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "list_files",
        "description": "Files in the bundle with kind and size.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_sheets",
        "description": (
            "Sheets of a workbook with their numeric blocks (A1 ranges, shape, header row)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"file": {"type": "string"}},
            "required": ["file"],
        },
    },
    {
        "name": "peek_range",
        "description": (
            "Cell values of an A1 range (at most 400 cells) with the header of each column."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "file": {"type": "string"},
                "sheet": {"type": "string"},
                "range": {"type": "string"},
            },
            "required": ["file", "sheet", "range"],
        },
    },
    {
        "name": "compare_ranges",
        "description": (
            "Independent recomputation: align two ranges value by value and report how many "
            "agree, the maximum absolute difference, and whether one is an affine transform "
            "of the other."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "file1": {"type": "string"},
                "sheet1": {"type": "string"},
                "range1": {"type": "string"},
                "file2": {"type": "string"},
                "sheet2": {"type": "string"},
                "range2": {"type": "string"},
            },
            "required": ["file1", "sheet1", "range1", "file2", "sheet2", "range2"],
        },
    },
    {
        "name": "get_caption",
        "description": "Caption text and panel labels of a figure (Fig1, FigS2, Table1).",
        "input_schema": {
            "type": "object",
            "properties": {"fig_id": {"type": "string"}},
            "required": ["fig_id"],
        },
    },
    {
        "name": "get_image",
        "description": (
            "Metadata of a figure image or panel: figure, source file, size, content type, "
            "bounding box."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"image_id": {"type": "string"}},
            "required": ["image_id"],
        },
    },
    {
        "name": "compare_panels",
        "description": (
            "Independent recomputation: structural similarity and normalized correlation "
            "between two panels (ids from the finding) after resizing to the same shape, for "
            "identity and flipped variants."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"panel1": {"type": "string"}, "panel2": {"type": "string"}},
            "required": ["panel1", "panel2"],
        },
    },
    {
        "name": "get_reference",
        "description": (
            "A reference-list entry, how it was resolved, and the indexed record (title, "
            "year, DOI, abstract)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"index": {"type": "integer"}},
            "required": ["index"],
        },
    },
    {
        "name": "get_citation_context",
        "description": "Sentences of the manuscript that cite a reference number.",
        "input_schema": {
            "type": "object",
            "properties": {"index": {"type": "integer"}},
            "required": ["index"],
        },
    },
    {
        "name": "search_text",
        "description": (
            "Case-insensitive search in the manuscript text and captions; returns up to 10 "
            "sentences with their section."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
]


class AuditTools:
    def __init__(self, audit: Path | str) -> None:
        self.audit = Path(audit)
        self.manifest = Manifest.model_validate_json((self.audit / "manifest.json").read_text())
        self.calls: list[dict[str, Any]] = []

    # -- lazy data ---------------------------------------------------------------------
    @cached_property
    def document(self) -> Document | None:
        p = self.audit / "parsed" / "document.json"
        return Document.model_validate_json(p.read_text()) if p.exists() else None

    @cached_property
    def cells(self) -> pd.DataFrame | None:
        p = self.audit / "parsed" / "cells.parquet"
        return pd.read_parquet(p) if p.exists() else None

    @cached_property
    def blocks(self) -> list[dict[str, Any]]:
        p = self.audit / "parsed" / "blocks.json"
        if not p.exists():
            return []
        data = json.loads(p.read_text())
        return data.get("blocks", data) if isinstance(data, dict) else data

    @cached_property
    def panels(self) -> dict[str, Any]:
        p = self.audit / "parsed" / "panels.json"
        return json.loads(p.read_text()) if p.exists() else {"images": [], "panels": []}

    @cached_property
    def resolved(self) -> dict[int, dict[str, Any]]:
        p = self.audit / "parsed" / "references_resolved.json"
        if not p.exists():
            return {}
        return {r["index"]: r for r in json.loads(p.read_text())["resolutions"]}

    # -- dispatch ----------------------------------------------------------------------
    def call(self, name: str, args: dict[str, Any]) -> str:
        fn = getattr(self, f"tool_{name}", None)
        if fn is None:
            return json.dumps({"error": f"unknown tool {name}"})
        try:
            out = fn(**{("range_" if k == "range" else k): v for k, v in args.items()})
        except Exception as exc:  # noqa: BLE001 - the model sees the error, the run continues
            out = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        text = json.dumps(out, default=str)
        self.calls.append({"tool": name, "args": args, "chars": len(text)})
        return text[:12000]

    # -- tools -------------------------------------------------------------------------
    def tool_list_files(self) -> Any:
        return [{"path": f.path, "kind": f.kind, "bytes": f.bytes} for f in self.manifest.files]

    def tool_list_sheets(self, file: str) -> Any:
        out: dict[str, list[dict[str, Any]]] = {}
        for b in self.blocks:
            if b["file"] == file or b["file"].endswith(file):
                out.setdefault(b["sheet"], []).append(
                    {"range": b["range"], "shape": b["shape"], "header_row": b.get("header_row")}
                )
        return out or {"error": f"no blocks for {file}"}

    def _values(self, file: str, sheet: str, rng: str) -> tuple[np.ndarray, list[str]]:
        if self.cells is None:
            raise RuntimeError("no cell table")
        r1, c1, r2, c2 = parse_range(rng)
        df = self.cells
        sub = df[
            (df["file"].str.endswith(file))
            & (df["sheet"] == sheet)
            & (df["row"] >= r1)
            & (df["row"] <= r2)
            & (df["col"] >= c1)
            & (df["col"] <= c2)
        ]
        grid = np.full((r2 - r1 + 1, c2 - c1 + 1), np.nan)
        texts: list[str] = []
        for row in sub.itertuples(index=False):
            if row.dtype == "number":
                grid[row.row - r1, row.col - c1] = float(row.value)
            else:
                texts.append(f"{a1(row.row, row.col)}={str(row.value)[:40]}")
        return grid, texts

    def _header(self, file: str, sheet: str, col: int, top_row: int) -> str | None:
        if self.cells is None:
            return None
        df = self.cells
        sub = df[
            (df["file"].str.endswith(file))
            & (df["sheet"] == sheet)
            & (df["col"] == col)
            & (df["row"] < top_row)
            & (df["dtype"] == "text")
        ]
        if sub.empty:
            return None
        return str(sub.sort_values("row").iloc[-1]["value"])[:60]

    def tool_peek_range(self, file: str, sheet: str, range_: str) -> Any:
        r1, c1, r2, c2 = parse_range(range_)
        if (r2 - r1 + 1) * (c2 - c1 + 1) > 400:
            return {"error": "range too large; ask for at most 400 cells"}
        grid, texts = self._values(file, sheet, range_)
        headers = {
            a1(r1, c)[: -len(str(r1))]: self._header(file, sheet, c, r1) for c in range(c1, c2 + 1)
        }
        rows = [[None if np.isnan(v) else v for v in row] for row in grid.tolist()]
        return {"range": range_, "headers": headers, "rows": rows, "text_cells": texts[:40]}

    def tool_compare_ranges(
        self, file1: str, sheet1: str, range1: str, file2: str, sheet2: str, range2: str
    ) -> Any:
        a, _ = self._values(file1, sheet1, range1)
        b, _ = self._values(file2, sheet2, range2)
        a, b = a.ravel(), b.ravel()
        n = min(len(a), len(b))
        a, b = a[:n], b[:n]
        ok = ~(np.isnan(a) | np.isnan(b))
        a, b = a[ok], b[ok]
        if len(a) == 0:
            return {"compared": 0, "note": "no overlapping numeric cells"}
        equal = int(np.sum(np.isclose(a, b, rtol=0, atol=1e-12)))
        out: dict[str, Any] = {
            "compared": int(len(a)),
            "equal": equal,
            "max_abs_diff": float(np.max(np.abs(a - b))),
            "distinct_values_in_first": int(len(np.unique(a))),
        }
        if len(a) >= 4 and np.std(a) > 0:
            k, c = np.polyfit(a, b, 1)
            resid = b - (k * a + c)
            out["affine_fit"] = {
                "slope": round(float(k), 6),
                "intercept": round(float(c), 6),
                "max_residual": float(np.max(np.abs(resid))),
            }
        return out

    def tool_get_caption(self, fig_id: str) -> Any:
        if self.document is None:
            return {"error": "no manuscript"}
        for c in self.document.captions:
            if c.fig_id.lower() == fig_id.lower().replace(" ", "").replace(".", ""):
                return {"fig_id": c.fig_id, "panels": c.panel_labels, "text": c.text[:3000]}
        return {
            "error": f"no caption {fig_id}",
            "known": [c.fig_id for c in self.document.captions],
        }

    def tool_get_image(self, image_id: str) -> Any:
        for p in self.panels.get("panels", []):
            if p["panel_id"] == image_id:
                return {
                    k: p.get(k)
                    for k in (
                        "panel_id",
                        "image_id",
                        "fig_id",
                        "file",
                        "origin",
                        "bbox",
                        "width",
                        "height",
                        "content_type",
                    )
                }
        for i in self.panels.get("images", []):
            if i["image_id"] == image_id:
                return i
        return {"error": f"unknown image {image_id}"}

    def tool_compare_panels(self, panel1: str, panel2: str) -> Any:
        import cv2
        from skimage.metrics import structural_similarity

        paths = {p["panel_id"]: p["path"] for p in self.panels.get("panels", [])}
        if panel1 not in paths or panel2 not in paths:
            return {"error": "unknown panel id"}
        imgs = []
        for pid in (panel1, panel2):
            path = Path(paths[pid])
            if not path.exists():
                path = self.audit.parent.parent / paths[pid] if not path.is_absolute() else path
            img = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if img is None:
                return {"error": f"cannot read {paths[pid]}"}
            imgs.append(np.max(img, axis=2).astype(np.float32))
        a, b = imgs
        h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
        h, w = max(h, 16), max(w, 16)
        a = cv2.resize(a, (w, h))
        b = cv2.resize(b, (w, h))
        out = {}
        for name, bb in (
            ("identity", b),
            ("flip_h", b[:, ::-1]),
            ("flip_v", b[::-1, :]),
            ("rot180", b[::-1, ::-1]),
        ):
            ncc = (
                float(np.corrcoef(a.ravel(), bb.ravel())[0, 1])
                if a.std() > 0 and bb.std() > 0
                else 0.0
            )
            ssim = float(structural_similarity(a, bb, data_range=255.0))
            out[name] = {"ncc": round(ncc, 4), "ssim": round(ssim, 4)}
        best = max(out, key=lambda k: out[k]["ncc"])
        return {"resized_to": [w, h], "variants": out, "best_variant": best}

    def tool_get_reference(self, index: int) -> Any:
        if self.document is None:
            return {"error": "no manuscript"}
        ref = next((r for r in self.document.references if r.index == index), None)
        if ref is None:
            return {"error": f"no reference {index}"}
        res = self.resolved.get(index, {})
        work = res.get("work") or {}
        return {
            "index": index,
            "raw": ref.raw,
            "status": res.get("status"),
            "routes_agreeing": res.get("routes_agreeing"),
            "work": {
                k: work.get(k)
                for k in (
                    "title",
                    "authors",
                    "year",
                    "journal",
                    "volume",
                    "pages",
                    "doi",
                    "pmid",
                    "is_retracted",
                )
            },
            "abstract": (work.get("abstract") or "")[:2500],
            "notices": res.get("notices", [])[:5],
        }

    def tool_get_citation_context(self, index: int) -> Any:
        if self.document is None:
            return {"error": "no manuscript"}
        hits = [
            {"id": c.id, "section": c.section_id, "sentence": c.sentence}
            for c in self.document.citations
            if index in c.ref_indices
        ]
        return hits[:12] or {"note": f"reference {index} is not cited in a parsed sentence"}

    def tool_search_text(self, query: str) -> Any:
        if self.document is None:
            return {"error": "no manuscript"}
        q = query.lower()
        hits = []
        for sec in self.document.sections:
            for sent in re.split(r"(?<=[.!?])\s+", sec.text):
                if q in sent.lower():
                    hits.append({"section": sec.id, "sentence": sent[:400]})
                    if len(hits) >= 10:
                        return hits
        for c in self.document.captions:
            if q in c.text.lower():
                hits.append({"section": f"caption {c.fig_id}", "sentence": c.text[:400]})
        return hits[:10] or {"note": "no match"}
