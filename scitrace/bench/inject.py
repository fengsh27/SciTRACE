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
    "dup_panel_exact",
    "dup_panel_resized",
    "dup_panel_rotated",
    "dup_panel_partial",
    "copy_move_patch",
    "ref_wrong_year",
    "ref_swapped_authors",
    "ref_wrong_doi",
    "ref_fabricated",
    "ref_retracted",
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
    "dup_panel_exact": ("image_exact", "image_perceptual", "image_geometric"),
    "dup_panel_resized": ("image_exact", "image_perceptual", "image_geometric"),
    "dup_panel_rotated": ("image_exact", "image_perceptual", "image_geometric"),
    "dup_panel_partial": ("image_exact", "image_perceptual", "image_geometric"),
    "copy_move_patch": ("image_copy_move",),
    "ref_wrong_year": ("reference_mismatch",),
    "ref_swapped_authors": ("reference_mismatch",),
    "ref_wrong_doi": ("doi_mismatch",),
    "ref_fabricated": ("reference_not_found",),
    "ref_retracted": ("retraction_status",),
}
REF_TYPES = {
    "ref_wrong_year",
    "ref_swapped_authors",
    "ref_wrong_doi",
    "ref_fabricated",
    "ref_retracted",
}
IMAGE_TYPES = {
    "dup_panel_exact",
    "dup_panel_resized",
    "dup_panel_rotated",
    "dup_panel_partial",
    "copy_move_patch",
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
    used_panels: set[tuple[str, int]] = set()
    ref_types = [t for t in types if t in REF_TYPES]
    for t in types:
        if t in REF_TYPES:
            continue
        if t in IMAGE_TYPES:
            a = _inject_image(t, bundle, rng, used_panels)
            if a:
                anomalies.append(a)
            continue
        a = _inject_one(t, files, rng, stale_jobs, touched)
        if a:
            anomalies.append(a)
            touched.update((loc["file"], loc["sheet"]) for loc in a.locations)
    for path, sheet, col, overrides in stale_jobs:
        _patch_cached_values(path, sheet, col, overrides)
    if ref_types:
        anomalies.extend(_inject_references(ref_types, bundle, rng))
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


# -- image anomalies ------------------------------------------------------------------------


def _inject_image(t: str, bundle: Path, rng, used: set[tuple[str, int]]) -> Anomaly | None:
    import cv2

    spec_path = bundle / "figures.json"
    if not spec_path.exists():
        return None
    spec = json.loads(spec_path.read_text())
    figs = spec["figures"]

    def pick(kinds: set[str], exclude: set[tuple[str, int]]):
        options = [
            (fi, pi)
            for fi, f in enumerate(figs)
            for pi, p in enumerate(f["panels"])
            if p["kind"] in kinds and (f["file"], pi) not in exclude
        ]
        return options[int(rng.integers(0, len(options)))] if options else None

    def load(fi):
        return cv2.imread(str(bundle / figs[fi]["file"]), cv2.IMREAD_COLOR)

    def crop(img, box):
        x0, y0, x1, y1 = box
        return img[y0:y1, x0:x1]

    def place(img, box, patch):
        """Fit the patch into the slot preserving its aspect ratio; pad with white."""
        x0, y0, x1, y1 = box
        sw, sh = x1 - x0, y1 - y0
        ph, pw = patch.shape[:2]
        s = min(sw / pw, sh / ph)
        nw, nh = max(1, int(pw * s)), max(1, int(ph * s))
        resized = cv2.resize(patch, (nw, nh), interpolation=cv2.INTER_AREA)
        img[y0:y1, x0:x1] = 255
        img[y0 : y0 + nh, x0 : x0 + nw] = resized
        return [x0, y0, x0 + nw, y0 + nh]

    natural = {"micrograph", "blot"}
    textured = {"micrograph"}  # keypoint detectors need texture; blots have almost none
    if t == "copy_move_patch":
        src = pick({"micrograph"}, used)
        if src is None:
            return None
        fi, pi = src
        img = load(fi)
        box = figs[fi]["panels"][pi]["bbox"]
        panel = crop(img, box)
        h, w = panel.shape[:2]
        ph, pw = max(32, h // 3), max(32, w // 3)
        sy, sx = int(rng.integers(0, h - ph)), int(rng.integers(0, w - pw))
        for _ in range(50):
            dy, dx = int(rng.integers(0, h - ph)), int(rng.integers(0, w - pw))
            if abs(dy - sy) >= ph or abs(dx - sx) >= pw:
                break  # destination fully apart from the source; an overlapping copy only smears
        else:
            return None
        panel[dy : dy + ph, dx : dx + pw] = panel[sy : sy + ph, sx : sx + pw]
        img[box[1] : box[3], box[0] : box[2]] = panel
        cv2.imwrite(str(bundle / figs[fi]["file"]), img)
        used.add((figs[fi]["file"], pi))
        return Anomaly(
            t,
            [
                {
                    "file": figs[fi]["file"],
                    "bbox": [box[0] + sx, box[1] + sy, box[0] + sx + pw, box[1] + sy + ph],
                },
                {
                    "file": figs[fi]["file"],
                    "bbox": [box[0] + dx, box[1] + dy, box[0] + dx + pw, box[1] + dy + ph],
                },
            ],
            {"patch": [pw, ph]},
        )

    src = pick(textured if t == "dup_panel_partial" else natural, used)
    if src is None:
        return None
    fi, pi = src
    sb = figs[fi]["panels"][pi]["bbox"]
    size = (sb[2] - sb[0], sb[3] - sb[1])
    exclude = used | {(figs[fi]["file"], pi)}
    if t in ("dup_panel_exact", "dup_panel_rotated"):
        want = size
        if t == "dup_panel_rotated":
            op = str(rng.choice(["rot90", "rot180", "flip_lr", "flip_ud"]))
            if op == "rot90":
                want = (size[1], size[0])
        same = [
            (fj_, pj_)
            for fj_, f_ in enumerate(figs)
            for pj_, p_ in enumerate(f_["panels"])
            if p_["kind"] in natural
            and (f_["file"], pj_) not in exclude
            and (p_["bbox"][2] - p_["bbox"][0], p_["bbox"][3] - p_["bbox"][1]) == want
        ]
        if not same:
            return None
        dst = same[int(rng.integers(0, len(same)))]
    elif t == "dup_panel_resized":
        different = [
            (fj_, pj_)
            for fj_, f_ in enumerate(figs)
            for pj_, p_ in enumerate(f_["panels"])
            if p_["kind"] in natural
            and (f_["file"], pj_) not in exclude
            and (p_["bbox"][2] - p_["bbox"][0], p_["bbox"][3] - p_["bbox"][1]) != size
        ]
        dst = (
            different[int(rng.integers(0, len(different)))] if different else pick(natural, exclude)
        )
    else:
        dst = pick(textured if t == "dup_panel_partial" else natural, exclude)
    if dst is None:
        return None
    fj, pj = dst
    img_s = load(fi)
    sbox = figs[fi]["panels"][pi]["bbox"]
    patch = crop(img_s, sbox).copy()
    params: dict = {}
    if t == "dup_panel_rotated":
        patch = {
            "rot90": lambda p: cv2.rotate(p, cv2.ROTATE_90_CLOCKWISE),
            "rot180": lambda p: cv2.rotate(p, cv2.ROTATE_180),
            "flip_lr": lambda p: cv2.flip(p, 1),
            "flip_ud": lambda p: cv2.flip(p, 0),
        }[op](patch)
        params["transform"] = op
    elif t == "dup_panel_partial":
        h, w = patch.shape[:2]
        fy, fx = float(rng.uniform(0.55, 0.75)), float(rng.uniform(0.55, 0.75))
        y0, x0 = int(rng.uniform(0, h * (1 - fy))), int(rng.uniform(0, w * (1 - fx)))
        patch = patch[y0 : y0 + int(h * fy), x0 : x0 + int(w * fx)]
        params["crop"] = [x0, y0, int(w * fx), int(h * fy)]
        params["source_region"] = [
            sbox[0] + x0,
            sbox[1] + y0,
            sbox[0] + x0 + int(w * fx),
            sbox[1] + y0 + int(h * fy),
        ]
    img_d = load(fj) if fj != fi else img_s
    dbox = figs[fj]["panels"][pj]["bbox"]
    if t in ("dup_panel_exact", "dup_panel_rotated"):
        # destination slot has the (possibly transposed) source size: pixels stay identical
        ph_, pw_ = patch.shape[:2]
        dbox = [dbox[0], dbox[1], dbox[0] + pw_, dbox[1] + ph_]
        h, w = img_d.shape[:2]
        dbox = [dbox[0], dbox[1], min(dbox[2], w), min(dbox[3], h)]
        patch = patch[: dbox[3] - dbox[1], : dbox[2] - dbox[0]]
        img_d[dbox[1] : dbox[3], dbox[0] : dbox[2]] = patch
    else:
        dbox = place(img_d, dbox, patch)
        params["resized_to"] = [dbox[2] - dbox[0], dbox[3] - dbox[1]]
    cv2.imwrite(str(bundle / figs[fj]["file"]), img_d)
    if fj != fi:
        cv2.imwrite(str(bundle / figs[fi]["file"]), img_s)
    used.update({(figs[fi]["file"], pi), (figs[fj]["file"], pj)})
    return Anomaly(
        t,
        [
            {"file": figs[fi]["file"], "bbox": list(params.get("source_region", sbox))},
            {"file": figs[fj]["file"], "bbox": list(dbox)},
        ],
        params,
    )


def _inject_references(types: list[str], bundle: Path, rng) -> list[Anomaly]:
    """Mutate distinct entries of the reference list and rewrite the manuscript PDF."""
    from scitrace.bench.references import (
        fabricated_reference,
        retracted_reference,
        unused_doi,
        write_manuscript,
    )

    spec_path = bundle / "bundle_spec.json"
    if not spec_path.exists():
        return []
    spec = json.loads(spec_path.read_text())
    refs = spec.get("references", [])
    if not refs:
        return []
    order = [int(i) for i in rng.permutation(len(refs))]
    used = {r["doi"] for r in refs if r.get("doi")}
    anomalies: list[Anomaly] = []
    for t in types:
        if not order:
            break
        i = order.pop()
        entry = dict(refs[i])
        params: dict[str, object] = {}
        if t == "ref_wrong_year":
            delta = int(rng.choice([2, 3, 4])) * int(rng.choice([-1, 1]))
            params = {"year_true": entry["year"], "year_written": entry["year"] + delta}
            entry["year"] = entry["year"] + delta
        elif t == "ref_swapped_authors":
            if len(entry["authors"]) < 2:
                order.insert(0, i)
                continue
            authors = list(entry["authors"])
            j = len(authors) - 1
            authors[0], authors[j] = authors[j], authors[0]
            entry["authors"] = authors
            params = {"first_author_true": refs[i]["authors"][0]["family"]}
        elif t == "ref_wrong_doi":
            wrong = unused_doi(rng, used)
            used.add(wrong)
            params = {"doi_true": entry["doi"], "doi_written": wrong}
            entry["doi"], entry["with_doi"] = wrong, True
        elif t == "ref_fabricated":
            entry = fabricated_reference(rng)
        elif t == "ref_retracted":
            entry = retracted_reference(rng)
            params = {"doi": entry["doi"]}
        refs[i] = entry
        anomalies.append(
            Anomaly(
                type=t, locations=[{"file": "manuscript.pdf", "ref_index": i + 1}], params=params
            )
        )
    spec["references"] = refs
    spec_path.write_text(json.dumps(spec, indent=2))
    write_manuscript(bundle / "manuscript.pdf", spec.get("captions", []), refs)
    return anomalies
