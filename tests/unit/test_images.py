from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from scitrace.bench.figures import compose, make_panel
from scitrace.config import ImagesConfig
from scitrace.engines.imagedup import find_copy_move, run_imagedup
from scitrace.ingest.images import SourceImage, split_panels

CFG = ImagesConfig()


def _figure(tmp_path: Path, seed: int, kinds: list[str], name: str = "fig.png"):
    rng = np.random.default_rng(seed)
    panels = [make_panel(rng, k, 200, 160) for k in kinds]
    canvas, boxes = compose(panels, cols=3)
    path = tmp_path / name
    cv2.imwrite(str(path), canvas)
    return path, panels, boxes, kinds


def test_panel_splitting_recovers_grid(tmp_path: Path) -> None:
    path, panels, boxes, kinds = _figure(
        tmp_path, 1, ["micrograph", "blot", "plot", "micrograph", "blot"]
    )
    src = SourceImage("img1", str(path), "supplementary/fig.png", "Fig1", "supplementary")
    found = split_panels(src, tmp_path / "panels")
    content = [p for p in found if p.content_type != "text"]

    def inside(p, b):
        return (
            p.bbox[0] >= b[0] - 3
            and p.bbox[1] >= b[1] - 3
            and p.bbox[2] <= b[2] + 3
            and p.bbox[3] <= b[3] + 3
        )

    # every true panel box holds at least one detected panel, and the four natural-image
    # panels are recovered whole (a plot may be cut at its internal white space)
    for b, k in zip(boxes, kinds, strict=True):
        hits = [p for p in content if inside(p, b)]
        assert hits, (b, k)
        if k != "plot":
            assert (
                len(hits) == 1
                and abs(hits[0].bbox[0] - b[0]) <= 3
                and abs(hits[0].bbox[2] - b[2]) <= 3
            )
    for p in content:
        assert sum(1 for b in boxes if inside(p, b)) == 1, (p.bbox, boxes)


def _panels(tmp_path: Path, path: Path, image_id: str, fig_id: str):
    src = SourceImage(image_id, str(path), f"supplementary/{path.name}", fig_id, "supplementary")
    return split_panels(src, tmp_path / "panels")


def test_exact_perceptual_and_geometric_matches(tmp_path: Path) -> None:
    rng = np.random.default_rng(5)
    a = make_panel(rng, "micrograph", 220, 180)
    b = make_panel(rng, "micrograph", 220, 180)
    c = make_panel(rng, "blot", 220, 180)
    exact_copy = a.copy()
    flipped = cv2.flip(b, 1)
    resized = cv2.resize(a, (176, 144), interpolation=cv2.INTER_AREA)
    resized = cv2.copyMakeBorder(
        resized, 18, 18, 22, 22, cv2.BORDER_CONSTANT, value=(255, 255, 255)
    )
    h, w = b.shape[:2]
    part = b[20:150, 30:200]
    M = cv2.getRotationMatrix2D((part.shape[1] / 2, part.shape[0] / 2), 25, 1.0)
    rotated_part = cv2.warpAffine(part, M, (220, 180), borderValue=(255, 255, 255))
    fig1, _ = compose([a, b, c], cols=3)
    fig2, _ = compose(
        [exact_copy, flipped, resized, rotated_part, make_panel(rng, "blot", 220, 180)], cols=3
    )
    p1, p2 = tmp_path / "Fig1.png", tmp_path / "Fig2.png"
    cv2.imwrite(str(p1), fig1)
    cv2.imwrite(str(p2), fig2)
    panels = _panels(tmp_path, p1, "i1", "Fig1") + _panels(tmp_path, p2, "i2", "Fig2")
    out = run_imagedup(panels, CFG, overlay_dir=tmp_path / "cmp")
    kinds = {(m.kind, m.transform) for m in out.matches}
    assert ("exact", "identity") in kinds  # a == exact_copy
    assert any(k == "exact" and "flip_lr" in t for k, t in kinds) or any(
        k == "perceptual" and "flip" in t for k, t in kinds
    )
    assert any(
        m.kind in ("perceptual", "geometric")
        for m in out.matches
        if "i1_p01" in (m.panel1, m.panel2) and "i2_p03" in (m.panel1, m.panel2)
    )
    assert any(m.kind == "geometric" and m.transform == "similarity" for m in out.matches)
    for m in out.matches:
        assert m.overlay and Path(m.overlay).exists()
    # no match between the unrelated blots
    assert not any({"i1_p03", "i2_p05"} == {m.panel1, m.panel2} for m in out.matches)


def test_copy_move_within_panel() -> None:
    rng = np.random.default_rng(9)
    from scitrace.ingest.images import Panel

    panel = make_panel(rng, "micrograph", 260, 220)
    assert (
        find_copy_move(
            Panel(
                "p",
                "i",
                "f",
                None,
                "supplementary",
                (0, 0, 260, 220),
                "",
                260,
                220,
                "micrograph",
                50,
                0.1,
                0.0,
            ),
            cv2.cvtColor(panel, cv2.COLOR_BGR2GRAY),
            CFG,
        )
        is None
    )
    patched = panel.copy()
    patched[150:210, 180:250] = panel[20:80, 30:100]
    m = find_copy_move(
        Panel(
            "p",
            "i",
            "f",
            None,
            "supplementary",
            (0, 0, 260, 220),
            "",
            260,
            220,
            "micrograph",
            50,
            0.1,
            0.0,
        ),
        cv2.cvtColor(patched, cv2.COLOR_BGR2GRAY),
        CFG,
    )
    assert m is not None and m.kind == "copy_move"
    regions = [m.region1, m.region2]
    assert any(r[0] >= 25 and r[1] >= 15 and r[2] <= 105 and r[3] <= 85 for r in regions)
    assert any(r[0] >= 175 and r[1] >= 145 for r in regions)


def test_clean_figures_produce_no_matches(tmp_path: Path) -> None:
    p1, _, _, _ = _figure(tmp_path, 11, ["micrograph", "blot", "plot", "micrograph"], "Fig1.png")
    p2, _, _, _ = _figure(tmp_path, 12, ["blot", "micrograph", "plot", "plot"], "Fig2.png")
    panels = _panels(tmp_path, p1, "i1", "Fig1") + _panels(tmp_path, p2, "i2", "Fig2")
    out = run_imagedup(panels, CFG)
    assert out.matches == [], [(m.kind, m.panel1, m.panel2, m.detail) for m in out.matches]
