"""Synthetic figure images for the benchmark: composite figures of micrograph-, blot- and
plot-like panels with white gutters and letter labels. Panel boxes are recorded so the injector
can duplicate, transform or patch panels with exact ground truth."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

GUTTER = 24
LABEL_H = 28


def micrograph(rng: np.random.Generator, w: int, h: int) -> np.ndarray:
    """Cell-like image with enough fine structure for keypoint detectors: smoothed background
    noise, puncta, larger blobs and a few filaments."""
    yy, xx = np.mgrid[0:h, 0:w]
    img = 25 + cv2.GaussianBlur(rng.uniform(0, 90, (h, w)).astype(np.float32), (0, 0), 1.6)
    for _ in range(int(rng.integers(15, 35))):
        cx, cy, r = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(5, 14)
        img += (
            120 * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * r * r)) * rng.uniform(0.5, 1.0)
        )
    for _ in range(int(rng.integers(120, 220))):
        cx, cy, r = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(1.0, 2.5)
        img += (
            140 * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * r * r)) * rng.uniform(0.4, 1.0)
        )
    img = img.astype(np.float32)
    for _ in range(int(rng.integers(3, 7))):
        pts = np.cumsum(rng.normal(0, 12, (int(rng.integers(5, 12)), 2)), axis=0)
        pts += [rng.uniform(0, w), rng.uniform(0, h)]
        cv2.polylines(
            img, [pts.astype(np.int32)], False, float(rng.uniform(90, 200)), 1, cv2.LINE_AA
        )
    img += rng.normal(0, 6, img.shape)
    g = np.clip(img, 0, 255).astype(np.uint8)
    tint = int(rng.integers(0, 3))
    out = np.zeros((h, w, 3), np.uint8)
    out[:, :, tint] = g
    out[:, :, (tint + 1) % 3] = (g * 0.25).astype(np.uint8)
    return out


def blot(rng: np.random.Generator, w: int, h: int) -> np.ndarray:
    img = np.full((h, w), 215, np.float32) + rng.normal(0, 4, (h, w))
    n_lanes = int(rng.integers(4, 8))
    lane_w = w // n_lanes
    for lane in range(n_lanes):
        for _ in range(int(rng.integers(1, 3))):
            y = rng.uniform(0.2 * h, 0.8 * h)
            bh = rng.uniform(4, 9)
            x0 = lane * lane_w + lane_w * 0.15
            x1 = (lane + 1) * lane_w - lane_w * 0.15
            yy, xx = np.mgrid[0:h, 0:w]
            band = np.exp(-((yy - y) ** 2) / (2 * bh * bh)) * ((xx >= x0) & (xx <= x1))
            img -= 170 * band * rng.uniform(0.4, 1.0)
    g = np.clip(img, 0, 255).astype(np.uint8)
    return cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)


def bar_plot(rng: np.random.Generator, w: int, h: int) -> np.ndarray:
    img = np.full((h, w, 3), 255, np.uint8)
    x0, y0, x1, y1 = int(0.15 * w), int(0.1 * h), int(0.95 * w), int(0.85 * h)
    cv2.line(img, (x0, y1), (x1, y1), (0, 0, 0), 2)
    cv2.line(img, (x0, y0), (x0, y1), (0, 0, 0), 2)
    n = int(rng.integers(3, 6))
    bw = (x1 - x0) // (n + 1)
    for i in range(n):
        bh = int(rng.uniform(0.2, 0.9) * (y1 - y0))
        bx = x0 + bw // 2 + i * bw
        cv2.rectangle(
            img, (bx, y1 - bh), (bx + bw // 2, y1), (int(rng.integers(60, 200)), 90, 90), -1
        )
        cv2.line(img, (bx + bw // 4, y1 - bh - 10), (bx + bw // 4, y1 - bh + 10), (0, 0, 0), 2)
    for k in range(5):
        y = y1 - k * (y1 - y0) // 4
        cv2.line(img, (x0 - 6, y), (x0, y), (0, 0, 0), 2)
        cv2.putText(img, str(k * 10), (2, y + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 0, 0), 1)
    return img


def make_panel(rng: np.random.Generator, kind: str, w: int, h: int) -> np.ndarray:
    return {"micrograph": micrograph, "blot": blot, "plot": bar_plot}[kind](rng, w, h)


def compose(
    panels: list[np.ndarray], cols: int
) -> tuple[np.ndarray, list[tuple[int, int, int, int]]]:
    rows = int(np.ceil(len(panels) / cols))
    pw = max(p.shape[1] for p in panels)
    ph = max(p.shape[0] for p in panels)
    W = GUTTER + cols * (pw + GUTTER)
    H = GUTTER + rows * (ph + LABEL_H + GUTTER)
    canvas = np.full((H, W, 3), 255, np.uint8)
    boxes: list[tuple[int, int, int, int]] = []
    for i, p in enumerate(panels):
        r, c = divmod(i, cols)
        x = GUTTER + c * (pw + GUTTER)
        y = GUTTER + r * (ph + LABEL_H + GUTTER) + LABEL_H
        cv2.putText(canvas, chr(97 + i), (x, y - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 2)
        canvas[y : y + p.shape[0], x : x + p.shape[1]] = p
        boxes.append((x, y, x + p.shape[1], y + p.shape[0]))
    return canvas, boxes


def write_figures(bundle: Path, seed: int, n_figures: int = 4) -> dict:
    rng = np.random.default_rng(seed + 77)
    supp = bundle / "supplementary"
    supp.mkdir(parents=True, exist_ok=True)
    spec: dict = {"figures": []}
    for f in range(1, n_figures + 1):
        n = int(rng.integers(4, 7))
        kinds = [str(rng.choice(["micrograph", "micrograph", "blot", "plot"])) for _ in range(n)]
        size = (int(rng.integers(220, 320)), int(rng.integers(180, 260)))  # typical panel sizes
        panels = [make_panel(rng, k, *size) for k in kinds]
        canvas, boxes = compose(panels, cols=3)
        name = f"Fig{f}.png"
        cv2.imwrite(str(supp / name), canvas)
        spec["figures"].append(
            {
                "file": f"supplementary/{name}",
                "fig_id": f"Fig{f}",
                "panels": [{"bbox": b, "kind": k} for b, k in zip(boxes, kinds, strict=True)],
            }
        )
    (bundle / "figures.json").write_text(json.dumps(spec, indent=2))
    return spec
