"""Duplication engine (plan 4.4; design doc 4.2).

Detects, across every numeric vector in every block of every file:
- contiguous shared sequences (rolling hash, extended to maximal runs);
- reordered copies (same multiset, different order);
- affine copies y = a x + b, including sign flips (rank-signature candidates, least-squares fit);
- rare-value overlap between blocks (scattered exact duplicates);
- identifier integrity (duplicate IDs, identical records under different IDs).

Every match reports how many comparisons were made so a reviewer can judge chance.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.stats import rankdata

from scitrace.config import DuplicationConfig
from scitrace.engines.vectors import NumericVector
from scitrace.ingest.tabular import CellTable, a1, parse_range

ENGINE = "duplication"
VERSION = "0.1"
MAX_BUCKET = 200  # window hashes shared by more locations than this are 'common patterns'


@dataclass
class SequenceMatch:
    vid1: int
    vid2: int
    start1: int
    start2: int
    length: int
    distinct_values: int
    orientation_differs: bool
    declared_copy: bool = False
    axis_like: bool = False
    expected_by_chance: float = 0.0
    same_header: bool = False
    explained_by: str | None = None


@dataclass
class ReorderedMatch:
    vid1: int
    vid2: int
    length: int
    distinct_values: int
    distinct_ratio: float = 1.0
    same_header: bool = False
    explained_by: str | None = None


@dataclass
class AffineMatch:
    vid1: int
    vid2: int
    length: int
    a: float
    b: float
    r2: float
    max_residual: float
    tolerance: float
    spearman: float
    explained_by: str | None = None


@dataclass
class RareValueOverlap:
    block1: str
    block2: str
    n_shared: int
    expected_by_chance: float
    shared_values: list[float]
    cells1: list[str]
    cells2: list[str]


@dataclass
class IdentifierIssue:
    kind: str  # duplicate_id | renamed_sample | duplicate_record
    block_id: str
    file: str
    sheet: str
    cells: list[str]
    labels: list[str]
    detail: str
    expected_by_chance: float | None = None


@dataclass
class DuplicationOutput:
    sequences: list[SequenceMatch] = field(default_factory=list)
    reordered: list[ReorderedMatch] = field(default_factory=list)
    affine: list[AffineMatch] = field(default_factory=list)
    rare_overlaps: list[RareValueOverlap] = field(default_factory=list)
    identifier_issues: list[IdentifierIssue] = field(default_factory=list)
    n_vectors: int = 0
    n_windows_indexed: int = 0
    n_pair_comparisons: int = 0
    n_affine_fits: int = 0
    common_patterns_skipped: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequences": [asdict(m) for m in self.sequences],
            "reordered": [asdict(m) for m in self.reordered],
            "affine": [asdict(m) for m in self.affine],
            "rare_overlaps": [asdict(m) for m in self.rare_overlaps],
            "identifier_issues": [asdict(m) for m in self.identifier_issues],
            "n_vectors": self.n_vectors,
            "n_windows_indexed": self.n_windows_indexed,
            "n_pair_comparisons": self.n_pair_comparisons,
            "n_affine_fits": self.n_affine_fits,
            "common_patterns_skipped": self.common_patterns_skipped,
        }


# -- normalization --------------------------------------------------------------------


class ValueIds:
    """Map normalized values (9 significant digits) to small integers for hashing."""

    def __init__(self) -> None:
        self._ids: dict[str, int] = {}
        self.values: list[float] = []

    def encode(self, values: np.ndarray) -> np.ndarray:
        out = np.empty(len(values), dtype=np.int64)
        for i, x in enumerate(values):
            key = f"{x:.9g}"
            idx = self._ids.get(key)
            if idx is None:
                idx = len(self.values)
                self._ids[key] = idx
                self.values.append(float(key))
            out[i] = idx
        return out


_Q = np.arange(1, 201, dtype=float)


def _is_simple_fraction(x: float, max_q: int = 200) -> bool:
    """x = p / q with q <= max_q (percentages of small counts, means of small integer sets):
    high-precision digits but low entropy, so shared occurrences are not evidence."""
    prod = x * _Q
    return bool(np.any(np.abs(prod - np.round(prod)) < 1e-6 * np.maximum(1.0, np.abs(prod))))


def _simple_fraction_mask(values: np.ndarray, chunk: int = 20000) -> np.ndarray:
    out = np.zeros(len(values), dtype=bool)
    for start in range(0, len(values), chunk):
        v = values[start : start + chunk, None] * _Q[None, :]
        out[start : start + chunk] = np.any(
            np.abs(v - np.round(v)) < 1e-6 * np.maximum(1.0, np.abs(v)), axis=1
        )
    return out


def _sig_digits(x: float) -> int:
    s = f"{abs(x):.9g}"
    if "e" in s:
        s = s.split("e")[0]
    s = s.replace(".", "").lstrip("0")
    return len(s.rstrip("0")) if s else 0


def _is_monotone(values: np.ndarray) -> bool:
    d = np.diff(values)
    return bool(len(d) >= 2 and (np.all(d > 0) or np.all(d < 0)))


def _informative_mask(values: np.ndarray, cfg: DuplicationConfig) -> np.ndarray:
    excl = np.isin(values, np.array(cfg.exclude_values, dtype=float))
    small_int = (values == np.round(values)) & (np.abs(values) < cfg.exclude_small_integers_below)
    return ~(excl | small_int)


# -- sequences ------------------------------------------------------------------------


def _extend(
    ids1: np.ndarray, ids2: np.ndarray, s1: int, s2: int, k: int, same: bool
) -> tuple[int, int, int]:
    while s1 > 0 and s2 > 0 and ids1[s1 - 1] == ids2[s2 - 1]:
        s1 -= 1
        s2 -= 1
    e1, e2 = s1 + k, s2 + k
    limit1 = len(ids1)
    if same:
        limit1 = min(limit1, s2) if s1 < s2 else limit1
    while e1 < limit1 and e2 < len(ids2) and ids1[e1] == ids2[e2]:
        e1 += 1
        e2 += 1
    return s1, s2, e1 - s1


def find_sequences(
    vectors: list[NumericVector],
    ids: dict[int, np.ndarray],
    cfg: DuplicationConfig,
    out: DuplicationOutput,
) -> list[SequenceMatch]:
    k = min(cfg.windows) if cfg.windows else cfg.min_sequence_length
    k = max(k, 3)
    index: dict[bytes, list[tuple[int, int]]] = defaultdict(list)
    by_vid = {v.vid: v for v in vectors}
    for v in vectors:
        a = ids[v.vid]
        if len(a) < k:
            continue
        inf = _informative_mask(v.values, cfg)
        wins = sliding_window_view(a, k)
        inf_wins = sliding_window_view(inf, k)
        for off in range(len(wins)):
            w = wins[off]
            if inf_wins[off].sum() * 2 < k:
                continue
            if len(np.unique(w)) < 3:
                continue
            index[w.tobytes()].append((v.vid, off))
            out.n_windows_indexed += 1

    seen: set[tuple[int, int, int, int, int]] = set()
    # (va, vb, ob - oa) -> list of (start1, end1) already extended; a window inside one of
    # them belongs to a run we have, so long identical columns cost O(n), not O(n^2).
    diagonals: dict[tuple[int, int, int], list[tuple[int, int]]] = defaultdict(list)
    matches: list[SequenceMatch] = []
    for bucket in index.values():
        if len(bucket) < 2:
            continue
        if len(bucket) > MAX_BUCKET:
            out.common_patterns_skipped += 1
            continue
        for i in range(len(bucket)):
            for j in range(i + 1, len(bucket)):
                (va, oa), (vb, ob) = bucket[i], bucket[j]
                out.n_pair_comparisons += 1
                same = va == vb
                if same and abs(oa - ob) < k:
                    continue
                if same and oa > ob:
                    oa, ob = ob, oa
                if (va, oa) > (vb, ob):
                    va, oa, vb, ob = vb, ob, va, oa
                diag = (va, vb, ob - oa)
                if any(st <= oa <= en for st, en in diagonals[diag]):
                    continue
                s1, s2, length = _extend(ids[va], ids[vb], oa, ob, k, same)
                diagonals[diag].append((s1, s1 + length - 1))
                if length < cfg.min_sequence_length:
                    continue
                key = (va, s1, vb, s2, length) if (va, s1) <= (vb, s2) else (vb, s2, va, s1, length)
                if key in seen:
                    continue
                seen.add(key)
                seg = by_vid[va].values[s1 : s1 + length]
                distinct = len(np.unique(np.round(seg, 9)))
                if distinct < 3 or distinct < 0.5 * length:
                    continue  # low-entropy runs (e.g. saturated thresholds) are not evidence
                v1, v2 = by_vid[key[0]], by_vid[key[2]]
                seg1 = v1.values[key[1] : key[1] + length]
                seg2 = v2.values[key[3] : key[3] + length]
                # Chance expectation of a shared run this long between two vectors drawing
                # from their own value sets: windows1 * windows2 / min(distinct)^length.
                d_min = min(len(np.unique(ids[key[0]])), len(np.unique(ids[key[2]])))
                n_win = (len(v1) - length + 1) * (len(v2) - length + 1)
                if d_min > 1:
                    log_chance = math.log(n_win) - length * math.log(d_min)
                    chance = math.exp(log_chance) if log_chance > -700 else 0.0
                else:
                    chance = float("inf")
                if chance > cfg.max_chance_runs:
                    continue
                matches.append(
                    SequenceMatch(
                        vid1=key[0],
                        vid2=key[2],
                        start1=key[1],
                        start2=key[3],
                        length=length,
                        distinct_values=distinct,
                        orientation_differs=v1.orientation != v2.orientation,
                        declared_copy=v1.has_formulas or v2.has_formulas,
                        axis_like=_is_monotone(seg1) and _is_monotone(seg2),
                        expected_by_chance=round(chance, 6),
                        same_header=bool(
                            v1.label and v2.label and v1.label.strip() == v2.label.strip()
                        ),
                    )
                )
    matches.sort(key=lambda m: (-m.length, m.vid1, m.start1, m.vid2, m.start2))
    return matches


# -- reordered ------------------------------------------------------------------------


def find_reordered(
    vectors: list[NumericVector],
    ids: dict[int, np.ndarray],
    cfg: DuplicationConfig,
    exact_pairs: set[tuple[int, int]],
) -> list[ReorderedMatch]:
    groups: dict[bytes, list[int]] = defaultdict(list)
    for v in vectors:
        a = ids[v.vid]
        if len(a) < cfg.min_reorder_length or len(np.unique(a)) < 3:
            continue
        if _informative_mask(v.values, cfg).sum() * 2 < len(a):
            continue
        groups[np.sort(a).tobytes()].append(v.vid)
    matches: list[ReorderedMatch] = []
    by_vid = {v.vid: v for v in vectors}
    for members in groups.values():
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                va, vb = members[i], members[j]
                if (va, vb) in exact_pairs or np.array_equal(ids[va], ids[vb]):
                    continue  # identical in order: already a sequence match
                distinct = len(np.unique(ids[va]))
                ratio = distinct / len(ids[va])
                if ratio < 0.6:
                    continue  # too few distinct values to make a permutation meaningful
                la, lb = by_vid[va].label, by_vid[vb].label
                matches.append(
                    ReorderedMatch(
                        vid1=va,
                        vid2=vb,
                        length=len(ids[va]),
                        distinct_values=distinct,
                        distinct_ratio=round(ratio, 3),
                        same_header=bool(la and lb and la.strip() == lb.strip()),
                    )
                )
    return matches


# -- affine ---------------------------------------------------------------------------


def affine_tolerance(y: np.ndarray, decimals: int) -> float:
    """An exact affine copy agrees with the fit to the rounding precision of the stored values:
    one unit in the last stored decimal, or 1e-9 of the largest magnitude for full floats."""
    return max(10.0 ** (-decimals), 1e-9 * float(np.max(np.abs(y))) if len(y) else 0.0)


def find_affine(
    vectors: list[NumericVector], cfg: DuplicationConfig, out: DuplicationOutput
) -> list[AffineMatch]:
    """Candidates share a rank signature (or its reverse for sign flips); a match must then be
    exact to stored precision, not merely well correlated. Real tables are full of vectors with
    R^2 above 0.999 that are not copies: proportional peptide rows, thresholds of the same
    animals at two ages, statistics-export columns."""
    groups: dict[bytes, list[tuple[int, int]]] = defaultdict(list)
    by_vid = {v.vid: v for v in vectors}
    for v in vectors:
        if len(v) < 6 or v.is_id_like:
            continue
        inf = _informative_mask(v.values, cfg)
        if inf.sum() < 6 or inf.sum() * 2 < len(v):
            continue  # sparse rows (mostly zeros or small counts) share rank patterns trivially
        if len(np.unique(np.round(v.values, 9))) < max(4, int(0.5 * len(v))):
            continue
        if np.std(v.values) == 0:
            continue
        r_up = rankdata(v.values).astype(np.float64)
        r_dn = rankdata(-v.values).astype(np.float64)
        groups[r_up.tobytes()].append((v.vid, +1))
        groups[r_dn.tobytes()].append((v.vid, -1))
    matches: list[AffineMatch] = []
    done: set[tuple[int, int]] = set()
    for members in groups.values():
        if len(members) < 2:
            continue
        if len(members) > MAX_BUCKET:
            out.common_patterns_skipped += 1
            continue
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                (va, sa), (vb, sb) = members[i], members[j]
                if va == vb:
                    continue
                pair = (min(va, vb), max(va, vb))
                if pair in done:
                    continue
                done.add(pair)
                v1, v2 = by_vid[pair[0]], by_vid[pair[1]]
                x, y = v1.values, v2.values
                if len(x) != len(y) or np.allclose(x, y):
                    continue
                out.n_affine_fits += 1
                a, b = np.polyfit(x, y, 1)
                pred = a * x + b
                ss_res = float(np.sum((y - pred) ** 2))
                ss_tot = float(np.sum((y - y.mean()) ** 2))
                r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
                max_res = float(np.max(np.abs(y - pred)))
                tol = affine_tolerance(y, v2.decimals)
                if r2 < cfg.affine_r2_threshold or max_res > tol:
                    continue
                matches.append(
                    AffineMatch(
                        vid1=pair[0],
                        vid2=pair[1],
                        length=len(x),
                        a=float(a),
                        b=float(b),
                        r2=float(r2),
                        max_residual=max_res,
                        tolerance=tol,
                        spearman=float(sa * sb),
                    )
                )
    return matches


# -- rare value overlap ---------------------------------------------------------------


def find_rare_overlaps(
    table: CellTable, covered: set[tuple[str, str, str]], *, min_sig: int = 6, min_shared: int = 4
) -> list[RareValueOverlap]:
    """Scattered exact duplicates of high-precision values between two blocks. Values with
    fewer than ``min_sig`` significant digits collide by chance too often to be evidence."""
    per_block: dict[str, dict[str, list[str]]] = {}
    sizes: dict[str, int] = {}
    for block in table.blocks:
        sc = table.sheet(block.file, block.sheet)
        r1, c1, r2, c2 = parse_range(block.range)
        rare: dict[str, list[str]] = defaultdict(list)
        keys = [
            (r, c)
            for r in range(r1, r2 + 1)
            for c in range(c1, c2 + 1)
            if (r, c) in sc.numeric and c not in block.id_columns
        ]
        n = len(keys)
        if keys:
            vals = np.array([sc.numeric[k] for k in keys], dtype=float)
            cand = vals != np.round(vals)
            cand &= ~_simple_fraction_mask(vals)
            for idx in np.nonzero(cand)[0]:
                x = float(vals[idx])
                if _sig_digits(x) < min_sig:
                    continue
                r, c = keys[idx]
                cell = a1(r, c)
                if (block.file, block.sheet, cell) in covered:
                    continue
                rare[f"{x:.9g}"].append(cell)
        per_block[block.block_id] = rare
        sizes[block.block_id] = n
    overlaps: list[RareValueOverlap] = []
    ids = list(per_block)
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            a, b = per_block[ids[i]], per_block[ids[j]]
            shared = sorted(set(a) & set(b))
            if len(shared) < min_shared:
                continue
            expected = sizes[ids[i]] * sizes[ids[j]] / 10**min_sig
            if len(shared) < 5 * expected:
                continue
            overlaps.append(
                RareValueOverlap(
                    block1=ids[i],
                    block2=ids[j],
                    n_shared=len(shared),
                    expected_by_chance=round(expected, 4),
                    shared_values=[float(s) for s in shared[:50]],
                    cells1=[a[s][0] for s in shared[:50]],
                    cells2=[b[s][0] for s in shared[:50]],
                )
            )
    return overlaps


# -- identifiers ----------------------------------------------------------------------


def find_identifier_issues(
    table: CellTable, dependent: set[tuple[str, str, int]] | None = None
) -> list[IdentifierIssue]:
    """``dependent`` lists (file, sheet, col) columns known to be functions of other columns
    (formula, inferred relation or affine copy); they add no independent evidence to a record."""
    dependent = dependent or set()
    issues: list[IdentifierIssue] = []
    for block in table.blocks:
        sc = table.sheet(block.file, block.sheet)
        r1, c1, r2, c2 = parse_range(block.range)
        rows = list(range(r1, r2 + 1))
        label_col = c1 - 1 if (c1 - 1) in block.id_columns else None
        labels = {r: sc.text.get((r, label_col)) for r in rows} if label_col else {}
        if label_col:
            present = [lab for lab in labels.values() if lab]
            uniq = set(present)
            if present and len(uniq) >= 0.9 * len(present) and len(uniq) < len(present):
                dupes = defaultdict(list)
                for r, lab in labels.items():
                    if lab:
                        dupes[lab].append(a1(r, label_col))
                for lab, cells in dupes.items():
                    if len(cells) > 1:
                        issues.append(
                            IdentifierIssue(
                                kind="duplicate_id",
                                block_id=block.block_id,
                                file=block.file,
                                sheet=block.sheet,
                                cells=cells,
                                labels=[lab],
                                detail=f"identifier '{lab}' appears {len(cells)} times "
                                "in a column that is otherwise unique",
                            )
                        )
        data_cols = [
            c
            for c in range(c1, c2 + 1)
            if c not in block.id_columns and not any((r, c) in sc.formulas for r in rows)
        ]
        data_cols = [c for c in data_cols if (block.file, block.sheet, c) not in dependent]
        if len(data_cols) < 2:
            continue
        n_complete = sum(1 for r in rows if all((r, c) in sc.numeric for c in data_cols))
        space = 1.0
        for c in data_cols:
            space *= max(1, len({sc.numeric[(r, c)] for r in rows if (r, c) in sc.numeric}))
        expected_pairs = n_complete * (n_complete - 1) / 2 / space
        seen: dict[bytes, int] = {}
        for r in rows:
            vals = [sc.numeric.get((r, c)) for c in data_cols]
            if any(v is None for v in vals):
                continue
            arr = np.array(vals, dtype=float)
            if len(np.unique(np.round(arr, 9))) < 2:
                continue
            key = np.round(arr, 9).tobytes()
            if key in seen:
                r0 = seen[key]
                lab0, lab1 = labels.get(r0), labels.get(r)
                kind = "renamed_sample" if lab0 and lab1 and lab0 != lab1 else "duplicate_record"
                issues.append(
                    IdentifierIssue(
                        kind=kind,
                        block_id=block.block_id,
                        file=block.file,
                        sheet=block.sheet,
                        expected_by_chance=round(expected_pairs, 5),
                        cells=[
                            f"{a1(r0, data_cols[0])}:{a1(r0, data_cols[-1])}",
                            f"{a1(r, data_cols[0])}:{a1(r, data_cols[-1])}",
                        ],
                        labels=[lab0 or "", lab1 or ""],
                        detail=f"rows {r0} and {r} hold identical values across "
                        f"{len(data_cols)} columns",
                    )
                )
            else:
                seen[key] = r
    return issues


# -- driver ---------------------------------------------------------------------------


def run_duplication(
    table: CellTable,
    vectors: list[NumericVector],
    cfg: DuplicationConfig,
    *,
    derived_columns: set[tuple[str, str, int]] | None = None,
    declared_shared: set[tuple[str, str]] | None = None,
) -> DuplicationOutput:
    """Run all detectors. ``derived_columns`` are (file, sheet, col) explained by formulas or
    inferred relationships; ``declared_shared`` are (file, sheet) pairs disclosed as reused."""
    derived_columns = derived_columns or set()
    declared_shared = declared_shared or set()
    out = DuplicationOutput(n_vectors=len(vectors))
    usable = [v for v in vectors if not v.is_id_like]
    enc = ValueIds()
    ids = {v.vid: enc.encode(v.values) for v in usable}
    by_vid = {v.vid: v for v in vectors}

    def explanation(v1: NumericVector, v2: NumericVector) -> str | None:
        for v in (v1, v2):
            if v.orientation == "col" and (v.file, v.sheet, v.index) in derived_columns:
                return "derived_column"
        if (v1.file, v1.sheet) in declared_shared and (v2.file, v2.sheet) in declared_shared:
            return "declared_shared"
        return None

    out.sequences = find_sequences(usable, ids, cfg, out)
    for m in out.sequences:
        m.explained_by = explanation(by_vid[m.vid1], by_vid[m.vid2])
    full = [m for m in out.sequences if m.length == len(by_vid[m.vid1]) == len(by_vid[m.vid2])]
    exact_pairs = {(m.vid1, m.vid2) for m in full} | {(m.vid2, m.vid1) for m in full}
    out.reordered = find_reordered(usable, ids, cfg, exact_pairs)
    for m in out.reordered:
        m.explained_by = explanation(by_vid[m.vid1], by_vid[m.vid2])
    out.affine = find_affine(usable, cfg, out)
    for m in out.affine:
        m.explained_by = explanation(by_vid[m.vid1], by_vid[m.vid2])

    covered: set[tuple[str, str, str]] = set()
    for m in out.sequences:
        for vid, start in ((m.vid1, m.start1), (m.vid2, m.start2)):
            v = by_vid[vid]
            for i in range(start, start + m.length):
                covered.add((v.file, v.sheet, v.cell(i)))
    for m in [*out.reordered, *out.affine]:
        for vid in (m.vid1, m.vid2):
            v = by_vid[vid]
            covered.update((v.file, v.sheet, v.cell(i)) for i in range(len(v)))
    out.rare_overlaps = find_rare_overlaps(
        table, covered, min_sig=cfg.rare_min_sig_digits, min_shared=cfg.rare_min_shared
    )
    dependent = set(derived_columns)
    for m in out.affine:
        v1, v2 = by_vid[m.vid1], by_vid[m.vid2]
        if v1.block_id == v2.block_id and v1.orientation == v2.orientation == "col":
            dependent.add((v2.file, v2.sheet, max(v1.index, v2.index)))
    out.identifier_issues = find_identifier_issues(table, dependent)
    return out


def coverage_by_block_pair(
    out: DuplicationOutput, vectors: list[NumericVector]
) -> dict[tuple[str, str], dict[str, Any]]:
    """Group sequence matches by unordered block pair with the cells covered on each side."""
    by_vid = {v.vid: v for v in vectors}
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for m in out.sequences:
        v1, v2 = by_vid[m.vid1], by_vid[m.vid2]
        key = tuple(sorted((v1.block_id, v2.block_id)))
        g = groups.setdefault(
            key,
            {
                "matches": [],
                "cells": {key[0]: set(), key[1]: set()},
                "ranges": [],
                "max_length": 0,
                "explained_by": None,
                "declared_copy": False,
                "transposed": False,
                "axis_like": True,
            },
        )
        g["matches"].append(m)
        g["max_length"] = max(g["max_length"], m.length)
        g["explained_by"] = g["explained_by"] or m.explained_by
        g["declared_copy"] = g["declared_copy"] or m.declared_copy
        g["transposed"] = g["transposed"] or m.orientation_differs
        g["axis_like"] = g["axis_like"] and m.axis_like
        g["same_header"] = g.get("same_header", True) and m.same_header
        g["ranges"].append(
            (
                v1.file,
                v1.sheet,
                v1.range(m.start1, m.start1 + m.length - 1),
                v2.file,
                v2.sheet,
                v2.range(m.start2, m.start2 + m.length - 1),
                m.length,
                m.axis_like,
                m.explained_by,
            )
        )
        for v, start in ((v1, m.start1), (v2, m.start2)):
            g["cells"][v.block_id].update(v.cell(i) for i in range(start, start + m.length))
    return groups


def block_numeric_counts(table: CellTable) -> dict[str, int]:
    counts: dict[str, int] = {}
    for block in table.blocks:
        sc = table.sheet(block.file, block.sheet)
        r1, c1, r2, c2 = parse_range(block.range)
        counts[block.block_id] = sum(
            1
            for r in range(r1, r2 + 1)
            for c in range(c1, c2 + 1)
            if (r, c) in sc.numeric and c not in block.id_columns
        )
    return counts


def expected_chance_runs(n_windows: int, n_distinct_values: int, k: int) -> float:
    """Crude expectation of chance k-window collisions among n_windows windows."""
    if n_distinct_values <= 1:
        return float("inf")
    space = float(n_distinct_values) ** k
    return n_windows * (n_windows - 1) / 2 / space if math.isfinite(space) else 0.0
