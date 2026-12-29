"""Inject labelled anomalies into a synthetic bundle and write ground_truth.json."""

from __future__ import annotations

import json
import re
import shutil
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

ANOMALY_TYPES = [
    "dup_sequence",
    "affine_copy",
    "reordered_copy",
    "transposed_block",
    "derived_column",
    "renamed_sample",
    "duplicate_id",
    "stale_cached",
    "seeded_block",
    "exact_target_block",
    "standardized_reuse",
]

# Which deterministic detector is expected to catch each anomaly type.
EXPECTED_DETECTOR = {
    "dup_sequence": ("sequence",),
    "transposed_block": ("sequence",),
    "affine_copy": ("affine",),
    "reordered_copy": ("reordered",),
    "derived_column": ("derived", "affine"),
    "renamed_sample": ("identifier", "sequence"),
    "duplicate_id": ("identifier",),
    "stale_cached": ("stale",),
    "seeded_block": ("seed_recovery",),
    "exact_target_block": ("exact_target", "rng_screen"),
    "standardized_reuse": ("standardized_reuse",),
}


@dataclass
class Anomaly:
    type: str
    locations: list[dict[str, str]]
    params: dict[str, object] = field(default_factory=dict)


def _numeric_cols(ws) -> list[int]:
    cols = []
    for c in range(2, ws.max_column + 1):
        v = ws.cell(row=2, column=c).value
        if isinstance(v, int | float):
            cols.append(c)
    return cols


def _col_values(ws, c: int) -> list[float]:
    return [float(ws.cell(row=r, column=c).value) for r in range(2, ws.max_row + 1)]


def _rng_pick(rng, items):
    return items[int(rng.integers(0, len(items)))]


def inject(bundle_dir: Path | str, types: list[str], seed: int = 0) -> list[Anomaly]:
    bundle = Path(bundle_dir)
    rng = np.random.default_rng(seed + 1000)
    files = sorted((bundle / "source_data").glob("*.xlsx"))
    anomalies: list[Anomaly] = []
    stale_jobs: list[tuple[Path, str, int, dict[int, float]]] = []
    touched: set[tuple[str, str]] = set()
    for t in types:
        a = _inject_one(t, files, rng, stale_jobs, touched)
        if a:
            anomalies.append(a)
            touched.update((loc["file"], loc["sheet"]) for loc in a.locations)
    for path, sheet, col, overrides in stale_jobs:
        _patch_cached_values(path, sheet, col, overrides)
    (bundle / "ground_truth.json").write_text(json.dumps([asdict(a) for a in anomalies], indent=2))
    return anomalies


def _inject_one(
    t: str, files: list[Path], rng, stale_jobs, touched: set[tuple[str, str]]
) -> Anomaly | None:
    """Pick an untouched sheet anywhere in the bundle; secondary targets come from the same
    workbook so that only one file is rewritten per anomaly."""
    candidates: list[tuple[Path, str]] = []
    for path in files:
        wb = load_workbook(path, read_only=True)
        for ws in wb.worksheets:
            if ws.max_row >= 13 and (f"source_data/{path.name}", ws.title) not in touched:
                candidates.append((path, ws.title))
        wb.close()
    if not candidates:
        return None
    path, title = _rng_pick(rng, candidates)
    wb = load_workbook(path)
    ws = wb[title]
    cols = _numeric_cols(ws)
    raw_cols = [c for c in cols if not (isinstance(ws.cell(row=2, column=c).value, str))]
    n = ws.max_row - 1
    f = f"source_data/{path.name}"
    L = get_column_letter

    if t == "dup_sequence":
        others = [w for w in wb.worksheets if w is not ws and w.max_row >= 13]
        fresh_o = [w for w in others if (f, w.title) not in touched]
        if not fresh_o:
            return None
        tgt = _rng_pick(rng, fresh_o)
        tcols = _numeric_cols(tgt)
        src_c, dst_c = _rng_pick(rng, raw_cols), _rng_pick(rng, tcols)
        if tgt is ws and dst_c == src_c:
            return None
        length = int(rng.integers(6, min(15, n, tgt.max_row - 1) + 1))
        s0 = int(rng.integers(2, n + 2 - length))
        d0 = int(rng.integers(2, tgt.max_row + 2 - length))
        for i in range(length):
            tgt.cell(row=d0 + i, column=dst_c).value = ws.cell(row=s0 + i, column=src_c).value
        wb.save(path)
        return Anomaly(
            t,
            [
                {
                    "file": f,
                    "sheet": ws.title,
                    "range": f"{L(src_c)}{s0}:{L(src_c)}{s0 + length - 1}",
                },
                {
                    "file": f,
                    "sheet": tgt.title,
                    "range": f"{L(dst_c)}{d0}:{L(dst_c)}{d0 + length - 1}",
                },
            ],
            {"length": length},
        )

    if t in ("affine_copy", "reordered_copy"):
        others = [w for w in wb.worksheets if w is not ws and w.max_row - 1 == n]
        fresh_o = [w for w in others if (f, w.title) not in touched]
        if not fresh_o and len(raw_cols) < 2:
            return None
        tgt = _rng_pick(rng, fresh_o) if fresh_o else ws
        tcols = [c for c in _numeric_cols(tgt) if not (tgt is ws and c in raw_cols[:1])]
        src_c = raw_cols[0]
        dst_c = _rng_pick(rng, [c for c in tcols if not (tgt is ws and c == src_c)])
        vals = np.array(_col_values(ws, src_c))
        dec = max(len(str(v).split(".")[1]) if "." in str(v) else 0 for v in vals)
        if t == "affine_copy":
            a = float(_rng_pick(rng, [0.5, 1.5, 2.0, 2.5, -1.0, 0.25]))
            b = float(_rng_pick(rng, [0.0, 1.0, 10.0, 0.5, -3.0]))
            new = np.round(a * vals + b, dec + 1)
            params = {"a": a, "b": b}
        else:
            new = vals.copy()
            rng.shuffle(new)
            params = {}
        for i, v in enumerate(new):
            tgt.cell(row=2 + i, column=dst_c).value = float(v)
        wb.save(path)
        return Anomaly(
            t,
            [
                {"file": f, "sheet": ws.title, "range": f"{L(src_c)}2:{L(src_c)}{n + 1}"},
                {"file": f, "sheet": tgt.title, "range": f"{L(dst_c)}2:{L(dst_c)}{n + 1}"},
            ],
            params,
        )

    if t == "transposed_block":
        new_ws = wb.create_sheet(f"{ws.title}_T")
        src_cols = raw_cols[: min(3, len(raw_cols))]
        new_ws.cell(row=1, column=1).value = "measure"
        for j, c in enumerate(src_cols):
            new_ws.cell(row=2 + j, column=1).value = f"condition_{j + 1}"  # relabelled
            for i, v in enumerate(_col_values(ws, c)):
                new_ws.cell(row=2 + j, column=2 + i).value = v
        wb.save(path)
        return Anomaly(
            t,
            [
                {
                    "file": f,
                    "sheet": ws.title,
                    "range": f"{L(src_cols[0])}2:{L(src_cols[-1])}{n + 1}",
                },
                {"file": f, "sheet": new_ws.title, "range": f"B2:{L(1 + n)}{1 + len(src_cols)}"},
            ],
            {"n_cols": len(src_cols)},
        )

    if t == "derived_column":
        if len(raw_cols) < 2:
            return None
        a, b = raw_cols[0], raw_cols[1]
        A, B = np.array(_col_values(ws, a)), np.array(_col_values(ws, b))
        relation = _rng_pick(rng, ["sum", "diff", "ratio", "scaled", "rel_change"])
        dec = 4
        if relation == "sum":
            vals, label = A + B, f"{L(a)} + {L(b)}"
        elif relation == "diff":
            vals, label = A - B, f"{L(a)} - {L(b)}"
        elif relation == "ratio":
            vals, label = A / B, f"{L(a)} / {L(b)}"
        elif relation == "scaled":
            vals, label = 2.5 * A, f"2.5 * {L(a)}"
        else:
            vals, label = (A - B) / B, f"({L(a)} - {L(b)}) / {L(b)}"
        new_c = ws.max_column + 1
        ws.cell(row=1, column=new_c).value = "measured_index"
        for i, v in enumerate(np.round(vals, dec)):
            ws.cell(row=2 + i, column=new_c).value = float(v)
        wb.save(path)
        return Anomaly(
            t,
            [{"file": f, "sheet": ws.title, "range": f"{L(new_c)}2:{L(new_c)}{n + 1}"}],
            {"relation": label},
        )

    if t == "renamed_sample":
        r_src, r_dst = (int(x) for x in rng.choice(np.arange(2, n + 2), size=2, replace=False))
        for c in cols:
            ws.cell(row=r_dst, column=c).value = ws.cell(row=r_src, column=c).value
        wb.save(path)
        last = L(max(cols))
        return Anomaly(
            t,
            [
                {"file": f, "sheet": ws.title, "range": f"{L(cols[0])}{r_src}:{last}{r_src}"},
                {"file": f, "sheet": ws.title, "range": f"{L(cols[0])}{r_dst}:{last}{r_dst}"},
            ],
        )

    if t == "duplicate_id":
        r_src, r_dst = (int(x) for x in rng.choice(np.arange(2, n + 2), size=2, replace=False))
        ws.cell(row=r_dst, column=1).value = ws.cell(row=r_src, column=1).value
        wb.save(path)
        return Anomaly(
            t,
            [
                {"file": f, "sheet": ws.title, "range": f"A{r_src}"},
                {"file": f, "sheet": ws.title, "range": f"A{r_dst}"},
            ],
        )

    if t == "seeded_block":
        from scitrace.engines.rng_generators import np_legacy_normal, py_gauss, r_rnorm

        gen_name, gen = _rng_pick(
            rng,
            [("numpy_legacy", np_legacy_normal), ("python_gauss", py_gauss), ("r_rnorm", r_rnorm)],
        )
        seed = int(rng.integers(1, 2000))  # inside the default shallow sweep
        c = raw_cols[0]
        mu, sd, dec = float(rng.uniform(10, 50)), float(rng.uniform(1, 5)), 3
        vals = np.round(mu + sd * gen(seed, n), dec)
        for i, v in enumerate(vals):
            ws.cell(row=2 + i, column=c).value = float(v)
        ws.cell(row=1, column=c).value = "measured_signal"
        wb.save(path)
        return Anomaly(
            t,
            [{"file": f, "sheet": ws.title, "range": f"{L(c)}2:{L(c)}{n + 1}"}],
            {"generator": gen_name, "seed": seed, "mu": mu, "sd": sd},
        )

    if t == "exact_target_block":
        targets = [(0.77, 0.055), (0.92, 0.025), (0.61, 0.04)]
        cols = raw_cols[: min(3, len(raw_cols))]
        for c, (tm, ts) in zip(cols, targets, strict=False):
            x = np.array(_col_values(ws, c))
            x = ts * (x - x.mean()) / x.std(ddof=1) + tm
            for i, v in enumerate(x):
                ws.cell(row=2 + i, column=c).value = float(v)
        wb.save(path)
        return Anomaly(
            t,
            [{"file": f, "sheet": ws.title, "range": f"{L(cols[0])}2:{L(cols[-1])}{n + 1}"}],
            {"targets": targets[: len(cols)]},
        )

    if t == "standardized_reuse":
        if len(raw_cols) < 2:
            return None
        src, dst = raw_cols[0], raw_cols[-1]
        x = np.array(_col_values(ws, src))
        z = (x - x.mean()) / x.std(ddof=1)
        new_mu, new_sd = float(rng.uniform(100, 200)), float(rng.uniform(5, 20))
        vals = np.round(np.sort(new_mu + new_sd * z), 3)
        for i, v in enumerate(vals):
            ws.cell(row=2 + i, column=dst).value = float(v)
        wb.save(path)
        return Anomaly(
            t,
            [
                {"file": f, "sheet": ws.title, "range": f"{L(src)}2:{L(src)}{n + 1}"},
                {"file": f, "sheet": ws.title, "range": f"{L(dst)}2:{L(dst)}{n + 1}"},
            ],
            {"mu": new_mu, "sd": new_sd},
        )

    if t == "stale_cached":
        a, b = raw_cols[0], raw_cols[1] if len(raw_cols) > 1 else raw_cols[0]
        new_c = ws.max_column + 1
        ws.cell(row=1, column=new_c).value = "sum_check"
        truth: dict[int, float] = {}
        for r in range(2, n + 2):
            ws.cell(row=r, column=new_c).value = f"={L(a)}{r}+{L(b)}{r}"
            truth[r] = float(ws.cell(row=r, column=a).value) + float(ws.cell(row=r, column=b).value)
        wb.save(path)
        stale_rows = sorted(int(x) for x in rng.choice(np.arange(2, n + 2), size=3, replace=False))
        overrides = {r: (truth[r] * 1.1 + 1.0 if r in stale_rows else truth[r]) for r in truth}
        stale_jobs.append((path, ws.title, new_c, overrides))
        return Anomaly(
            t,
            [{"file": f, "sheet": ws.title, "range": f"{L(new_c)}{r}"} for r in stale_rows],
            {"n_stale": len(stale_rows)},
        )
    return None


def _patch_cached_values(path: Path, sheet_name: str, col: int, values: dict[int, float]) -> None:
    """openpyxl writes formulas without cached values; add <v> elements to the sheet XML."""
    tmp = path.with_suffix(".tmp.xlsx")
    col_letter = get_column_letter(col)
    with zipfile.ZipFile(path) as zin:
        workbook_xml = zin.read("xl/workbook.xml").decode()
        rels_xml = zin.read("xl/_rels/workbook.xml.rels").decode()
        m = re.search(
            rf'<sheet[^>]*name="{re.escape(sheet_name)}"[^>]*r:id="(rId\d+)"', workbook_xml
        )
        if not m:
            m = re.search(
                rf'<sheet[^>]*r:id="(rId\d+)"[^>]*name="{re.escape(sheet_name)}"', workbook_xml
            )
        rid = m.group(1)
        target = re.search(rf'<Relationship[^>]*Id="{rid}"[^>]*Target="([^"]+)"', rels_xml)
        if not target:
            target = re.search(rf'<Relationship[^>]*Target="([^"]+)"[^>]*Id="{rid}"', rels_xml)
        sheet_path = "xl/" + target.group(1).lstrip("/").removeprefix("xl/")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == sheet_path:
                    xml = data.decode()

                    def repl(mo: re.Match) -> str:
                        row = int(mo.group("row"))
                        v = values.get(row)
                        if v is None:
                            return mo.group(0)
                        return f"{mo.group('open')}<f>{mo.group('f')}</f><v>{v!r}</v></c>"

                    xml = re.sub(
                        rf'(?P<open><c r="{col_letter}(?P<row>\d+)"[^>]*>)'
                        r"<f>(?P<f>[^<]*)</f>(?:<v\s*/>|<v></v>)?</c>",
                        repl,
                        xml,
                    )
                    data = xml.encode()
                zout.writestr(item, data)
    shutil.move(tmp, path)
