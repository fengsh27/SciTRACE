"""Image duplication engine (plan 4.5, duplication part; design doc 4.5).

Four matching tiers over the panels of every figure in a bundle:
1. exact: identical pixels (hash of the decoded image);
2. perceptual: perceptual hashes under flips and right-angle rotations, confirmed by SSIM on the
   aligned pair (compression, resizing, flips);
3. geometric: SIFT keypoints, ratio test and RANSAC similarity transform (rotation, scale,
   crop, partial overlap), reported with the transform and inlier statistics;
4. copy-move: SIFT self-matching inside one panel with a consistent offset.

Each match carries the comparison counts so the verifier can judge chance. Plots share axes and
tick labels, so they need stricter geometric thresholds than micrographs and blots.
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import cv2
import imagehash
import numpy as np
from PIL import Image
from skimage.metrics import structural_similarity

from scitrace.config import ImagesConfig
from scitrace.ingest.images import Panel

ENGINE = "imagedup"
VERSION = "0.1"
TRANSFORMS = ("identity", "flip_lr", "flip_ud", "rot90", "rot180", "rot270")


@dataclass
class ImageMatch:
    kind: str  # exact | perceptual | geometric | copy_move
    panel1: str
    panel2: str
    transform: str
    score: float  # ssim for perceptual, inlier ratio for geometric, matches for copy-move
    detail: dict[str, Any] = field(default_factory=dict)
    region1: tuple[int, int, int, int] | None = None
    region2: tuple[int, int, int, int] | None = None
    overlay: str | None = None
    explained_by: str | None = None


@dataclass
class ImageDupOutput:
    matches: list[ImageMatch] = field(default_factory=list)
    n_panels: int = 0
    n_pairs_hashed: int = 0
    n_pairs_sift: int = 0
    n_panels_copy_move: int = 0
    skipped_text_panels: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "matches": [asdict(m) for m in self.matches],
            "n_panels": self.n_panels,
            "n_pairs_hashed": self.n_pairs_hashed,
            "n_pairs_sift": self.n_pairs_sift,
            "n_panels_copy_move": self.n_panels_copy_move,
            "skipped_text_panels": self.skipped_text_panels,
        }


# -- loading ------------------------------------------------------------------------------


def _gray(path: str) -> np.ndarray | None:
    """Brightest channel rather than luminance: a blue (DAPI) channel is nearly black in
    luminance, which destroys keypoints and correlation; max over channels keeps it."""
    im = cv2.imread(path, cv2.IMREAD_COLOR)
    if im is None:
        return None
    return im.max(axis=2).astype(np.uint8)


def _apply(gray: np.ndarray, t: str) -> np.ndarray:
    if t == "identity":
        return gray
    if t == "flip_lr":
        return cv2.flip(gray, 1)
    if t == "flip_ud":
        return cv2.flip(gray, 0)
    if t == "rot90":
        return cv2.rotate(gray, cv2.ROTATE_90_CLOCKWISE)
    if t == "rot180":
        return cv2.rotate(gray, cv2.ROTATE_180)
    return cv2.rotate(gray, cv2.ROTATE_90_COUNTERCLOCKWISE)


def dominant_channel(path: str) -> tuple[int, float] | None:
    """Index of the dominant colour channel among bright pixels and how dominant it is
    (0 = grey image). Fluorescence channels of one field differ here while greys agree."""
    im = cv2.imread(path, cv2.IMREAD_COLOR)
    if im is None:
        return None
    bright = im[im.max(axis=2) > 60]
    if len(bright) < 100:
        return None
    means = bright.reshape(-1, 3).mean(axis=0)[::-1]  # BGR -> RGB
    total = float(means.sum()) or 1.0
    frac = means / total
    order = np.argsort(frac)[::-1]
    dominance = float(frac[order[0]] - frac[order[1]])
    return int(order[0]), dominance


def _usable(p: Panel) -> bool:
    return p.content_type != "text" and min(p.width, p.height) >= 60 and p.gray_std >= 8


# -- tier 1 and 2 -------------------------------------------------------------------------


def _hashes(gray: np.ndarray) -> dict[str, tuple[imagehash.ImageHash, imagehash.ImageHash]]:
    out = {}
    for t in TRANSFORMS:
        g = _apply(gray, t)
        pil = Image.fromarray(g)
        out[t] = (imagehash.phash(pil, hash_size=16), imagehash.dhash(pil, hash_size=16))
    return out


def _ssim_aligned(a: np.ndarray, b: np.ndarray) -> float:
    h = min(a.shape[0], b.shape[0], 256)
    w = min(a.shape[1], b.shape[1], 256)
    if h < 16 or w < 16:
        return 0.0
    a2 = cv2.resize(a, (w, h), interpolation=cv2.INTER_AREA)
    b2 = cv2.resize(b, (w, h), interpolation=cv2.INTER_AREA)
    win = 7 if min(h, w) >= 7 else 3
    return float(structural_similarity(a2, b2, win_size=win))


def find_exact_and_perceptual(
    panels: list[Panel], grays: dict[str, np.ndarray], cfg: ImagesConfig, out: ImageDupOutput
) -> list[ImageMatch]:
    matches: list[ImageMatch] = []
    # tier 1: identical decoded pixels (also under transforms)
    digests: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for p in panels:
        g = grays[p.panel_id]
        for t in TRANSFORMS:
            tg = _apply(g, t)
            key = hashlib.sha256(tg.tobytes()).hexdigest() + f"|{tg.shape}"
            digests[key].append((p.panel_id, t))
    exact_pairs: set[tuple[str, str]] = set()
    for members in digests.values():
        ids = sorted({pid for pid, _ in members})
        if len(ids) < 2:
            continue
        base = {pid: t for pid, t in members}
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                pair = (ids[i], ids[j])
                if pair in exact_pairs:
                    continue
                exact_pairs.add(pair)
                t1, t2 = base[ids[i]], base[ids[j]]
                transform = "identity" if t1 == t2 else f"{t1}->{t2}"
                matches.append(
                    ImageMatch("exact", ids[i], ids[j], transform, 1.0, {"pixels_identical": True})
                )
    # tier 2: perceptual hashes
    hashes = {p.panel_id: _hashes(grays[p.panel_id]) for p in panels}
    for i in range(len(panels)):
        for j in range(i + 1, len(panels)):
            a, b = panels[i], panels[j]
            pair = (a.panel_id, b.panel_id)
            if pair in exact_pairs:
                continue
            out.n_pairs_hashed += 1
            best: tuple[int, str] | None = None
            ha = hashes[a.panel_id]["identity"]
            for t, hb in hashes[b.panel_id].items():
                d = min(ha[0] - hb[0], ha[1] - hb[1])
                if best is None or d < best[0]:
                    best = (d, t)
            if best is None or best[0] > cfg.phash_max_distance:
                continue
            gb = _apply(grays[b.panel_id], best[1])
            ssim = _ssim_aligned(grays[a.panel_id], gb)
            if ssim < cfg.ssim_confirm_threshold:
                continue
            matches.append(
                ImageMatch(
                    "perceptual",
                    a.panel_id,
                    b.panel_id,
                    best[1],
                    round(ssim, 4),
                    {
                        "hash_distance": int(best[0]),
                        "ssim": round(ssim, 4),
                        "size1": [a.width, a.height],
                        "size2": [b.width, b.height],
                    },
                )
            )
    return matches


# -- tier 3: SIFT + RANSAC ----------------------------------------------------------------


def _features(gray: np.ndarray, max_features: int = 600):
    sift = cv2.SIFT_create(nfeatures=max_features, contrastThreshold=0.02)
    scale = 1.0
    g = gray
    if max(g.shape) > 1200:
        scale = 1200.0 / max(g.shape)
        g = cv2.resize(g, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    kps, des = sift.detectAndCompute(g, None)
    pts = (
        np.array([k.pt for k in kps], dtype=np.float32) / scale
        if kps
        else np.zeros((0, 2), np.float32)
    )
    return pts, des


def _geometric_pair(
    pts1, des1, pts2, des2, cfg: ImagesConfig, strict: bool
) -> dict[str, Any] | None:
    if des1 is None or des2 is None or len(des1) < 8 or len(des2) < 8:
        return None
    bf = cv2.BFMatcher(cv2.NORM_L2)
    knn = bf.knnMatch(des1, des2, k=2)
    good = [m for m, n in (p for p in knn if len(p) == 2) if m.distance < 0.75 * n.distance]
    min_inliers = cfg.sift_min_inliers * 2 if strict else max(8, int(cfg.sift_min_inliers * 0.7))
    if len(good) < min_inliers:
        return None
    src = pts1[[m.queryIdx for m in good]]
    dst = pts2[[m.trainIdx for m in good]]
    M, inl = cv2.estimateAffinePartial2D(
        src, dst, method=cv2.RANSAC, ransacReprojThreshold=4.0, maxIters=2000, confidence=0.995
    )
    if M is None or inl is None:
        return None
    n_inl = int(inl.sum())
    ratio = n_inl / len(good)
    min_ratio = cfg.sift_min_inlier_ratio * (1.5 if strict else 1.0)
    if n_inl < min_inliers or ratio < min_ratio:
        return None
    a, b = M[0, 0], M[0, 1]
    scale = float(math.hypot(a, b))
    angle = float(math.degrees(math.atan2(b, a)))
    inl_mask = inl.ravel().astype(bool)
    s_in, d_in = src[inl_mask], dst[inl_mask]
    region1 = tuple(
        int(v) for v in (s_in[:, 0].min(), s_in[:, 1].min(), s_in[:, 0].max(), s_in[:, 1].max())
    )
    region2 = tuple(
        int(v) for v in (d_in[:, 0].min(), d_in[:, 1].min(), d_in[:, 0].max(), d_in[:, 1].max())
    )
    return {
        "inliers": n_inl,
        "good_matches": len(good),
        "inlier_ratio": round(ratio, 3),
        "scale": round(scale, 4),
        "rotation_deg": round(angle, 2),
        "matrix": [[round(float(x), 5) for x in row] for row in M],
        "region1": region1,
        "region2": region2,
    }


def warped_ncc(g1: np.ndarray, g2: np.ndarray, M: np.ndarray) -> tuple[float, float]:
    """Warp g2 into g1's frame with the estimated transform and compare appearance on the
    overlap: normalized cross-correlation and the overlap fraction of the smaller panel."""
    h, w = g1.shape
    warped = cv2.warpAffine(g2, M, (w, h), flags=cv2.INTER_LINEAR, borderValue=0)
    footprint = (
        cv2.warpAffine(
            np.full(g2.shape, 255, np.uint8), M, (w, h), flags=cv2.INTER_NEAREST, borderValue=0
        )
        > 0
    )
    # saturated white is figure fill (rotation corners, padding), not image content
    mask = footprint & (g1 < 250) & (warped < 250)
    overlap = float(mask.sum())
    if overlap < 1500:
        return 0.0, 0.0
    a = g1[mask].astype(np.float32)
    b = warped[mask].astype(np.float32)
    a -= a.mean()
    b -= b.mean()
    denom = float(np.sqrt((a * a).sum() * (b * b).sum()))
    ncc = float((a * b).sum() / denom) if denom > 0 else 0.0
    return ncc, overlap / min(g1.size, g2.size)


def _hist(gray: np.ndarray) -> np.ndarray:
    h = cv2.calcHist([gray], [0], None, [32], [0, 256])
    return cv2.normalize(h, None).flatten()


def _flip_candidates(a: Panel, b: Panel, ha: np.ndarray, hb: np.ndarray) -> bool:
    """Mirror and 180-degree copies keep size and grey histogram; test flips only for those."""
    r_w, r_h = a.width / max(1, b.width), a.height / max(1, b.height)
    same_size = 0.8 <= r_w <= 1.25 and 0.8 <= r_h <= 1.25
    swapped = (
        0.8 <= a.width / max(1, b.height) <= 1.25 and 0.8 <= a.height / max(1, b.width) <= 1.25
    )
    return (same_size or swapped) and float(cv2.compareHist(ha, hb, cv2.HISTCMP_CORREL)) >= 0.85


def find_geometric(
    panels: list[Panel],
    grays: dict[str, np.ndarray],
    cfg: ImagesConfig,
    out: ImageDupOutput,
    skip_pairs: set[tuple[str, str]],
    *,
    max_pairs: int = 20000,
) -> list[ImageMatch]:
    feats = {p.panel_id: _features(grays[p.panel_id]) for p in panels}
    hists = {p.panel_id: _hist(grays[p.panel_id]) for p in panels}
    flipped_feats: dict[tuple[str, str], tuple] = {}
    matches: list[ImageMatch] = []
    for i in range(len(panels)):
        for j in range(i + 1, len(panels)):
            a, b = panels[i], panels[j]
            if (a.panel_id, b.panel_id) in skip_pairs:
                continue
            if out.n_pairs_sift >= max_pairs:
                return matches
            out.n_pairs_sift += 1
            strict = "plot" in (a.content_type, b.content_type) or "drawing" in (
                a.content_type,
                b.content_type,
            )
            variants = ["identity"]
            if _flip_candidates(a, b, hists[a.panel_id], hists[b.panel_id]):
                variants += ["flip_lr", "flip_ud", "rot90", "rot270"]
            accepted = None
            for flip in variants:
                if flip == "identity":
                    fb = feats[b.panel_id]
                    gb = grays[b.panel_id]
                else:
                    key = (b.panel_id, flip)
                    if key not in flipped_feats:
                        flipped_feats[key] = _features(_apply(grays[b.panel_id], flip))
                    fb = flipped_feats[key]
                    gb = _apply(grays[b.panel_id], flip)
                res = _geometric_pair(*feats[a.panel_id], *fb, cfg, strict)
                if res is None:
                    continue
                b_w, b_h = gb.shape[1], gb.shape[0]
                r1, r2 = res["region1"], res["region2"]
                area1 = (r1[2] - r1[0]) * (r1[3] - r1[1]) / max(1, a.width * a.height)
                area2 = (r2[2] - r2[0]) * (r2[3] - r2[1]) / max(1, b_w * b_h)
                if max(area1, area2) < (0.25 if strict else 0.1):
                    continue
                res["region_fraction1"], res["region_fraction2"] = round(area1, 3), round(area2, 3)
                # appearance check: keypoint geometry alone matches repetitive tissue and axes
                M = np.array(res["matrix"], dtype=np.float64)
                M_inv = cv2.invertAffineTransform(M)
                ncc, overlap = warped_ncc(grays[a.panel_id], gb, M_inv)
                res["ncc"], res["overlap_fraction"] = round(ncc, 4), round(overlap, 3)
                if ncc < (cfg.geometric_min_ncc_plot if strict else cfg.geometric_min_ncc):
                    continue
                accepted = (res, flip, r1, r2)
                break
            if accepted is None:
                continue
            res, flip, r1, r2 = accepted
            transform = (
                "similarity"
                if abs(res["rotation_deg"]) > 2 or abs(res["scale"] - 1) > 0.05
                else "translation"
            )
            res["layout_prone"] = strict  # plots and drawings share axes, labels and lanes
            zoomed_fraction = (
                res["region_fraction2"] if res["scale"] > 1 else res["region_fraction1"]
            )
            res["possible_inset"] = bool(
                abs(math.log(res["scale"])) > math.log(1.4) and zoomed_fraction >= 0.5
            )
            if flip != "identity":
                transform = f"{flip}+{transform}"
                res["flip"] = flip
            matches.append(
                ImageMatch(
                    "geometric", a.panel_id, b.panel_id, transform, res["inlier_ratio"], res, r1, r2
                )
            )
    return matches


# -- tier 4: copy-move ----------------------------------------------------------------------


def find_copy_move(
    panel: Panel,
    gray: np.ndarray,
    cfg: ImagesConfig,
    *,
    min_matches: int = 6,
    min_offset: int = 16,
) -> ImageMatch | None:
    """SIFT self-matching with one consistent offset, verified by normalized cross-correlation
    of the two regions after shifting. Repetitive biology (rows of cells, lanes) gives many
    self-matches with scattered offsets; a pasted patch gives one tight offset and NCC near 1."""
    if panel.content_type in ("plot", "text", "drawing"):
        return None
    pts, des = _features(gray, max_features=1500)
    if des is None or len(des) < 30:
        return None
    bf = cv2.BFMatcher(cv2.NORM_L2)
    knn = bf.knnMatch(des, des, k=3)
    offsets = []
    for cand in knn:
        cand = [m for m in cand if m.trainIdx != m.queryIdx]
        if len(cand) < 2:
            continue
        m, n = cand[0], cand[1]
        if m.distance < 0.7 * n.distance:
            p_, q_ = pts[m.queryIdx], pts[m.trainIdx]
            if math.hypot(*(q_ - p_)) >= min_offset:
                offsets.append((p_, q_))
    if len(offsets) < min_matches:
        return None
    vec = np.array([q_ - p_ for p_, q_ in offsets])
    sign = np.where(vec[:, 0] + 1e-9 * vec[:, 1] >= 0, 1, -1)[:, None]
    vec_n = vec * sign
    keys = np.round(vec_n / 3.0).astype(int)
    counts: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, k in enumerate(map(tuple, keys)):
        counts[k].append(idx)
    best_key, _ = max(counts.items(), key=lambda kv: len(kv[1]))
    members = [
        i
        for k, ids in counts.items()
        if abs(k[0] - best_key[0]) <= 1 and abs(k[1] - best_key[1]) <= 1
        for i in ids
    ]
    if len(members) < min_matches:
        return None
    off = vec_n[members].mean(axis=0)
    if float(np.std(vec_n[members], axis=0).max()) > 2.5:
        return None
    # order the pair so region1 is the source side of the normalized offset
    P = np.array([offsets[i][0] if sign[i, 0] > 0 else offsets[i][1] for i in members])
    Q = P + off
    region1 = tuple(int(v) for v in (P[:, 0].min(), P[:, 1].min(), P[:, 0].max(), P[:, 1].max()))
    region2 = tuple(int(v) for v in (Q[:, 0].min(), Q[:, 1].min(), Q[:, 0].max(), Q[:, 1].max()))
    if min(region1[2] - region1[0], region1[3] - region1[1]) < 24:
        return None  # thin strips are labels, scale bars or lane markers
    h_img, w_img = gray.shape
    for reg in (region1, region2):
        rw, rh = reg[2] - reg[0], reg[3] - reg[1]
        touches = reg[0] <= 6 or reg[1] <= 6 or reg[2] >= w_img - 6 or reg[3] >= h_img - 6
        if touches and max(rw, rh) / max(1, min(rw, rh)) > 2.5:
            return None  # border strip: lane ladders, axis labels, scale bars
    # regions must not overlap, and the shifted pixels must agree
    ix = max(0, min(region1[2], region2[2]) - max(region1[0], region2[0]))
    iy = max(0, min(region1[3], region2[3]) - max(region1[1], region2[1]))
    if ix * iy > 0.2 * (region1[2] - region1[0]) * (region1[3] - region1[1]):
        return None
    ncc = _shifted_ncc(gray, region1, off)
    if ncc < 0.9:
        return None
    return ImageMatch(
        "copy_move",
        panel.panel_id,
        panel.panel_id,
        "translation",
        float(len(members)),
        {
            "matches": len(members),
            "offset": [round(float(off[0]), 1), round(float(off[1]), 1)],
            "candidate_matches": len(offsets),
            "ncc": round(ncc, 4),
        },
        region1,
        region2,
    )


def _shifted_ncc(gray: np.ndarray, region: tuple[int, int, int, int], off: np.ndarray) -> float:
    x0, y0, x1, y1 = region
    dx, dy = int(round(float(off[0]))), int(round(float(off[1])))
    h, w = gray.shape
    sx0, sy0, sx1, sy1 = x0 + dx, y0 + dy, x1 + dx, y1 + dy
    if sx0 < 0 or sy0 < 0 or sx1 > w or sy1 > h or x1 - x0 < 8 or y1 - y0 < 8:
        return 0.0
    a = gray[y0:y1, x0:x1].astype(np.float32)
    b = gray[sy0:sy1, sx0:sx1].astype(np.float32)
    a -= a.mean()
    b -= b.mean()
    denom = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / denom) if denom > 0 else 0.0


# -- overlays -----------------------------------------------------------------------------


def render_overlay(m: ImageMatch, p1: Panel, p2: Panel, out_dir: Path) -> str:
    out_dir.mkdir(parents=True, exist_ok=True)
    a = cv2.imread(p1.path, cv2.IMREAD_COLOR)
    b = cv2.imread(p2.path, cv2.IMREAD_COLOR)
    if a is None or b is None:
        return ""
    if m.kind == "copy_move":
        canvas = a.copy()
        for reg, color in ((m.region1, (0, 0, 255)), (m.region2, (255, 0, 0))):
            if reg:
                cv2.rectangle(canvas, (reg[0], reg[1]), (reg[2], reg[3]), color, 2)
    else:
        if m.kind in ("exact", "perceptual") and m.transform not in ("identity",):
            t = m.transform.split("->")[-1]
            b = cv2.cvtColor(_apply(cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), t), cv2.COLOR_GRAY2BGR)
        for img, reg in ((a, m.region1), (b, m.region2)):
            if reg:
                cv2.rectangle(img, (reg[0], reg[1]), (reg[2], reg[3]), (0, 0, 255), 2)
        h = max(a.shape[0], b.shape[0])
        a = cv2.copyMakeBorder(
            a, 0, h - a.shape[0], 0, 0, cv2.BORDER_CONSTANT, value=(255, 255, 255)
        )
        b = cv2.copyMakeBorder(
            b, 0, h - b.shape[0], 0, 0, cv2.BORDER_CONSTANT, value=(255, 255, 255)
        )
        gap = np.full((h, 12, 3), 255, np.uint8)
        canvas = np.hstack([a, gap, b])
    path = out_dir / f"{m.kind}_{p1.panel_id}_{p2.panel_id}.png"
    cv2.imwrite(str(path), canvas)
    return str(path)


# -- driver -------------------------------------------------------------------------------


def run_imagedup(
    panels: list[Panel],
    cfg: ImagesConfig,
    *,
    overlay_dir: Path | None = None,
    max_sift_pairs: int = 20000,
) -> ImageDupOutput:
    out = ImageDupOutput(n_panels=len(panels))
    usable = [p for p in panels if _usable(p)]
    out.skipped_text_panels = len(panels) - len(usable)
    grays: dict[str, np.ndarray] = {}
    for p in usable:
        g = _gray(p.path)
        if g is not None:
            grays[p.panel_id] = g
    usable = [p for p in usable if p.panel_id in grays]
    by_id = {p.panel_id: p for p in usable}
    out.matches.extend(find_exact_and_perceptual(usable, grays, cfg, out))
    skip = {(m.panel1, m.panel2) for m in out.matches}
    out.matches.extend(find_geometric(usable, grays, cfg, out, skip, max_pairs=max_sift_pairs))
    for p in usable:
        out.n_panels_copy_move += 1
        m = find_copy_move(p, grays[p.panel_id], cfg)
        if m is not None:
            out.matches.append(m)
    # the same figure supplied twice (embedded in the PDF and as a publisher JPG) is expected
    colours = {p.panel_id: dominant_channel(p.path) for p in usable}
    for m in out.matches:
        p1, p2 = by_id[m.panel1], by_id[m.panel2]
        c1, c2 = colours.get(m.panel1), colours.get(m.panel2)
        if m.kind != "copy_move" and c1 and c2:
            different = c1[0] != c2[0] and min(c1[1], c2[1]) > 0.15
            m.detail["colour_channels_differ"] = bool(different)
        if (
            p1.fig_id
            and p1.fig_id == p2.fig_id
            and p1.origin != p2.origin
            and m.kind != "copy_move"
        ):
            m.explained_by = "same_figure_two_sources"
        if overlay_dir is not None:
            m.overlay = render_overlay(m, p1, p2, overlay_dir)
    return out
