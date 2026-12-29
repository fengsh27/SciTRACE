"""Image collection and panel segmentation for the image-duplication engine (plan 4.5).

Sources: raster images embedded in the manuscript (extracted by the PDF parser into
``parsed/images``) and image files under ``supplementary/`` (publisher figure JPGs, author TIFFs).
Composite figures are cut into panels along white gutters with a recursive XY-cut; a figure with
no gutters is one panel. Crops are written to ``parsed/panels``.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import cv2
import numpy as np

from scitrace.schemas.document import Document

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp"}


@dataclass
class SourceImage:
    image_id: str
    path: str
    file: str  # bundle-relative file the pixels came from (manuscript or supplementary file)
    fig_id: str | None
    origin: str  # embedded | supplementary
    width: int = 0
    height: int = 0


@dataclass
class Panel:
    panel_id: str
    image_id: str
    file: str
    fig_id: str | None
    origin: str
    bbox: tuple[int, int, int, int]  # x0, y0, x1, y1 in the source image
    path: str
    width: int
    height: int
    content_type: str  # micrograph | blot | plot | drawing | text | unknown
    gray_std: float
    edge_density: float
    text_like: float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ImageSet:
    images: list[SourceImage] = field(default_factory=list)
    panels: list[Panel] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def collect_images(
    audit_dir: Path | str,
    document: Document | None,
    manifest_files: list[str],
    bundle_path: Path | str | None = None,
) -> list[SourceImage]:
    """Embedded images from the parsed document plus supplementary image files."""
    audit = Path(audit_dir)
    out: list[SourceImage] = []
    seen_hashes: set[str] = set()
    if document is not None:
        for im in document.images:
            if not im.path or not Path(im.path).exists():
                continue
            digest = hashlib.sha256(Path(im.path).read_bytes()).hexdigest()
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            src_file = im.source_file or Path(document.source_path).name
            out.append(
                SourceImage(
                    image_id=im.id,
                    path=im.path,
                    file=src_file,
                    fig_id=im.fig_id,
                    origin=f"embedded:{src_file}",
                    width=im.width,
                    height=im.height,
                )
            )
    for rel in manifest_files:
        p = audit / "originals" / rel
        if not p.exists() and bundle_path is not None:
            p = Path(bundle_path) / rel
        if p.suffix.lower() not in IMAGE_EXT or not p.exists():
            continue
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        fig_id = _fig_id_from_name(p.stem)
        out.append(
            SourceImage(
                image_id=f"supp_{p.stem}",
                path=str(p),
                file=rel,
                fig_id=fig_id,
                origin="supplementary",
            )
        )
    return out


def _fig_id_from_name(stem: str) -> str | None:
    import re

    m = re.search(r"(?:^|_)(?:Fig|Figure)[_\s]?(S?\d+)", stem, re.I)
    if m:
        return f"Fig{m.group(1)}"
    m = re.search(r"Fig(\d+)_HTML", stem)
    return f"Fig{m.group(1)}" if m else None


# -- panel splitting ----------------------------------------------------------------------


def _read(path: str) -> np.ndarray | None:
    im = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if im is None:
        return None
    if im.ndim == 2:
        im = cv2.cvtColor(im, cv2.COLOR_GRAY2BGR)
    elif im.shape[2] == 4:
        alpha = im[:, :, 3:4].astype(np.float32) / 255.0
        rgb = im[:, :, :3].astype(np.float32)
        im = (rgb * alpha + 255.0 * (1 - alpha)).astype(np.uint8)
    elif im.shape[2] > 4:
        im = im[:, :, :3]
    if im.dtype != np.uint8:
        im = cv2.normalize(im.astype(np.float32), None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
    return im


def _gutters(
    mask_white: np.ndarray, axis: int, min_len: int, white_frac: float = 0.985
) -> list[tuple[int, int]]:
    frac = mask_white.mean(axis=1 - axis)
    runs: list[tuple[int, int]] = []
    start = None
    for i, f in enumerate(frac):
        if f >= white_frac:
            if start is None:
                start = i
        elif start is not None:
            if i - start >= min_len:
                runs.append((start, i))
            start = None
    if start is not None and len(frac) - start >= min_len:
        runs.append((start, len(frac)))
    return runs


def _trim(
    mask_white: np.ndarray, box: tuple[int, int, int, int]
) -> tuple[int, int, int, int] | None:
    x0, y0, x1, y1 = box
    sub = mask_white[y0:y1, x0:x1]
    rows = np.nonzero(sub.mean(axis=1) < 0.985)[0]
    cols = np.nonzero(sub.mean(axis=0) < 0.985)[0]
    if len(rows) == 0 or len(cols) == 0:
        return None
    return (x0 + int(cols[0]), y0 + int(rows[0]), x0 + int(cols[-1]) + 1, y0 + int(rows[-1]) + 1)


def xy_cut(
    mask_white: np.ndarray,
    box: tuple[int, int, int, int],
    *,
    min_side: int,
    min_gutter: int,
    parent_gaps: tuple[int, int] = (0, 0),
    depth: int = 0,
) -> list[tuple[int, int, int, int]]:
    """Grid XY-cut: white runs spanning the whole box along rows and along columns define a
    grid; each cell is trimmed and cut again. Nested cuts must use gaps at least as wide as
    the gutter that produced the cell on that axis, so white space inside a plot does not
    fragment it while real sub-gutters still do. Known limit: a bar plot whose white gaps span
    the whole figure (partly filled grid row) is cut into slivers and may be lost."""
    box_t = _trim(mask_white, box)
    if box_t is None:
        return []
    x0, y0, x1, y1 = box_t
    if x1 - x0 < min_side or y1 - y0 < min_side:
        return []
    if depth >= 5:
        return [box_t]
    sub = mask_white[y0:y1, x0:x1]
    cuts: list[list[int]] = []
    gaps: list[int] = []
    for axis in (0, 1):
        runs = [
            (a, b)
            for a, b in _gutters(sub, axis, max(min_gutter, parent_gaps[axis]))
            if a > 0 and b < sub.shape[axis]
        ]
        cuts.append([0] + [(a + b) // 2 for a, b in runs] + [sub.shape[axis]])
        gaps.append(min((b - a for a, b in runs), default=parent_gaps[axis]))
    if len(cuts[0]) == 2 and len(cuts[1]) == 2:
        return [box_t]
    parts: list[tuple[int, int, int, int]] = []
    for ra, rb in zip(cuts[0][:-1], cuts[0][1:], strict=False):
        for ca, cb in zip(cuts[1][:-1], cuts[1][1:], strict=False):
            cell = (x0 + ca, y0 + ra, x0 + cb, y0 + rb)
            parts.extend(
                xy_cut(
                    mask_white,
                    cell,
                    min_side=min_side,
                    min_gutter=min_gutter,
                    parent_gaps=(gaps[0], gaps[1]),
                    depth=depth + 1,
                )
            )
    return parts or [box_t]


def classify_content(gray: np.ndarray) -> tuple[str, float, float, float]:
    std = float(gray.std())
    edges = cv2.Canny(gray, 80, 160)
    edge_density = float((edges > 0).mean())
    white = float((gray > 235).mean())
    # text-like: many small connected components of dark pixels on white
    _, binv = cv2.threshold(gray, 160, 255, cv2.THRESH_BINARY_INV)
    n, _, stats, _ = cv2.connectedComponentsWithStats(binv, connectivity=8)
    small = sum(1 for i in range(1, n) if 4 <= stats[i, cv2.CC_STAT_AREA] <= 400)
    text_like = float(min(1.0, small / max(1.0, gray.size / 2000.0)))
    if white > 0.75 and text_like > 0.6:
        kind = "text"
    elif white > 0.6 and edge_density < 0.08:
        kind = "plot"
    elif white > 0.45:
        kind = "drawing"
    elif std < 25 and edge_density < 0.05:
        kind = "blot"
    else:
        kind = "micrograph"
    return kind, std, edge_density, text_like


def split_panels(
    source: SourceImage, out_dir: Path, *, min_side: int = 60, min_gutter: int = 6
) -> list[Panel]:
    im = _read(source.path)
    if im is None:
        return []
    h, w = im.shape[:2]
    source.width, source.height = w, h
    gray = im.max(axis=2).astype(np.uint8)  # brightest channel: keeps single-colour channels
    mask_white = im.min(axis=2) > 235  # white needs every channel high
    boxes = xy_cut(mask_white, (0, 0, w, h), min_side=min_side, min_gutter=min_gutter)
    if not boxes:
        boxes = [(0, 0, w, h)]
    out_dir.mkdir(parents=True, exist_ok=True)
    panels: list[Panel] = []
    for i, box in enumerate(boxes, start=1):
        x0, y0, x1, y1 = (int(v) for v in box)
        crop = im[y0:y1, x0:x1]
        g = gray[y0:y1, x0:x1]
        kind, std, edge, text_like = classify_content(g)
        pid = f"{source.image_id}_p{i:02d}"
        path = out_dir / f"{pid}.png"
        cv2.imwrite(str(path), crop)
        panels.append(
            Panel(
                panel_id=pid,
                image_id=source.image_id,
                file=source.file,
                fig_id=source.fig_id,
                origin=source.origin,
                bbox=(x0, y0, x1, y1),
                path=str(path),
                width=x1 - x0,
                height=y1 - y0,
                content_type=kind,
                gray_std=std,
                edge_density=edge,
                text_like=text_like,
            )
        )
    return panels


def build_image_set(
    audit_dir: Path | str,
    document: Document | None,
    manifest_files: list[str],
    *,
    min_side: int = 60,
    bundle_path: Path | str | None = None,
) -> ImageSet:
    audit = Path(audit_dir)
    image_set = ImageSet(images=collect_images(audit, document, manifest_files, bundle_path))
    for src in image_set.images:
        panels = split_panels(src, audit / "parsed" / "panels", min_side=min_side)
        if not panels:
            image_set.notes.append(f"{src.image_id}: could not be read")
        image_set.panels.extend(panels)
    return image_set
