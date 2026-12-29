"""Randomness and synthetic-data forensics (plan 4.3; design doc 4.4), Python-native subset.

Four detectors, each a bounded hypothesis test with its multiplicity recorded:
- screens: distribution family fit, moments, precision patterns (never above F1);
- exact-target: block means or SDs equal to a simple value at high precision;
- standardized-sequence reuse: the same z-scored sequence (also sorted or sign-flipped) under
  different target statistics;
- seed recovery: common generators (R, Python, NumPy) with an affine transform, bounded seed
  range, prefix fit and held-out validation.

Negative results are reported as "no generator matched within the searched space", never as
evidence of authenticity. Tests with R reference implementations (GRIM, SPRITE, digit tests)
are deferred by decision of the project owner.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
from scipy import stats

from scitrace.config import RandomnessConfig
from scitrace.engines.rng_generators import (
    GENERATORS,
    Generator,
    r_mt_keys_batch,
    r_rnorm_from_key,
    r_runif_from_key,
)
from scitrace.engines.vectors import NumericVector

ENGINE = "randomness"
VERSION = "0.1"


@dataclass
class Screen:
    vid: int
    n: int
    mean: float
    sd: float
    skew: float
    kurtosis: float
    best_family: str
    best_ks_p: float
    decimals_mode: int
    mixed_precision: bool
    full_precision_fraction: float
    flags: list[str]


@dataclass
class ExactTarget:
    vid: int
    statistic: str  # mean | sd_sample | sd_population
    value: float
    target: float
    n: int
    data_decimals: int
    chance: float


@dataclass
class StandardizedMatch:
    vid1: int
    vid2: int
    length: int
    kind: str  # identical | sorted | sign_flipped | sorted_sign_flipped
    mean1: float
    sd1: float
    mean2: float
    sd2: float
    max_z_diff: float


@dataclass
class SeedMatch:
    vid: int
    generator: str
    family: str
    seed: int
    a: float
    b: float
    n: int
    n_fit: int
    n_holdout: int
    max_residual: float
    tolerance: float
    seeds_searched: int
    generators_searched: int


@dataclass
class RandomnessOutput:
    screens: list[Screen] = field(default_factory=list)
    exact_targets: list[ExactTarget] = field(default_factory=list)
    standardized: list[StandardizedMatch] = field(default_factory=list)
    seeds: list[SeedMatch] = field(default_factory=list)
    seed_search: dict[str, Any] = field(default_factory=dict)
    n_vectors: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "screens": [asdict(s) for s in self.screens],
            "exact_targets": [asdict(e) for e in self.exact_targets],
            "standardized": [asdict(m) for m in self.standardized],
            "seeds": [asdict(m) for m in self.seeds],
            "seed_search": self.seed_search,
            "n_vectors": self.n_vectors,
        }


# -- helpers --------------------------------------------------------------------------------


def _sig_digits(x: float) -> int:
    s = f"{abs(x):.15g}"
    if "e" in s:
        s = s.split("e")[0]
    s = s.replace(".", "").strip("0")
    return len(s)


def _round_sig(x: float, sig: int) -> float:
    if x == 0 or not math.isfinite(x):
        return x
    return round(x, sig - int(math.floor(math.log10(abs(x)))) - 1)


def _usable(v: NumericVector, cfg: RandomnessConfig) -> bool:
    return (
        v.orientation == "col"
        and not v.is_id_like
        and not v.has_formulas
        and len(v) >= cfg.min_vector_length
        and len(np.unique(np.round(v.values, 9))) >= 5
        and float(np.std(v.values)) > 0
    )


# -- screens --------------------------------------------------------------------------------


TOOL_STATISTIC_HEADERS = (
    "p-value",
    "pvalue",
    "p value",
    "padj",
    "adjusted p",
    "fdr",
    "q-value",
    "qvalue",
    "log2foldchange",
    "log2 fold",
    "fold change",
    "fold enrichment",
    "basemean",
    "lfcse",
    "stat",
    "z-score",
    "zscore",
    "t-value",
    "expected",
    "score",
    "pep",
    "intensity",
    "lfq",
    "ibaq",
    "ratio",
    "mean",
    "average",
    "sd",
    "s.d.",
    "sem",
    "s.e.m",
    "std",
    "normalized",
    "normalised",
    "percent",
    "%",
    "coverage",
    "count",
)


def looks_like_tool_statistic(label: str | None) -> bool:
    """Column headers that name a computed statistic: full precision is expected there."""
    if not label:
        return False
    low = label.lower()
    return any(tok in low for tok in TOOL_STATISTIC_HEADERS)


def screen_vector(v: NumericVector, cfg: RandomnessConfig, per_value_decimals: list[int]) -> Screen:
    x = v.values
    n = len(x)
    fit_x = x if n <= 300 else np.random.default_rng(0).choice(x, 300, replace=False)
    mean, sd = float(np.mean(x)), float(np.std(x, ddof=1))
    skew = float(stats.skew(x)) if n > 2 else 0.0
    kurt = float(stats.kurtosis(x)) if n > 3 else 0.0
    fits: dict[str, float] = {}
    with np.errstate(all="ignore"):
        fits["normal"] = float(stats.kstest(fit_x, stats.norm(mean, sd).cdf).pvalue)
        lo, hi = float(np.min(x)), float(np.max(x))
        fits["uniform"] = (
            float(stats.kstest(fit_x, stats.uniform(lo, hi - lo).cdf).pvalue) if hi > lo else 0.0
        )
        if lo > 0:
            try:
                s_, loc_, scale_ = stats.lognorm.fit(fit_x, floc=0)
                fits["lognormal"] = float(
                    stats.kstest(fit_x, stats.lognorm(s_, loc_, scale_).cdf).pvalue
                )
                a_, loc_, scale_ = stats.gamma.fit(fit_x, floc=0)
                fits["gamma"] = float(stats.kstest(fit_x, stats.gamma(a_, loc_, scale_).cdf).pvalue)
            except Exception:  # noqa: BLE001
                pass
    best = max(fits, key=fits.get)
    counts: dict[int, int] = defaultdict(int)
    for d in per_value_decimals:
        counts[d] += 1
    mode = max(counts, key=counts.get) if counts else 0
    mixed = sum(1 for d, c in counts.items() if c >= 0.2 * n) >= 2
    full = float(np.mean([_sig_digits(float(val)) >= cfg.full_precision_sig_digits for val in x]))
    flags: list[str] = []
    if full >= cfg.full_precision_fraction and not looks_like_tool_statistic(v.label):
        flags.append("full_precision_values")
    # Distribution-family fit is descriptive only: integer counts, p-values and large tables
    # always reject simple families, and the plan says normality is never suspicious by itself.
    return Screen(v.vid, n, mean, sd, skew, kurt, best, fits[best], mode, mixed, full, flags)


# -- exact target ---------------------------------------------------------------------------


def exact_targets(v: NumericVector, cfg: RandomnessConfig, data_decimals: int) -> list[ExactTarget]:
    x = v.values
    n = len(x)
    out: list[ExactTarget] = []
    tol = 10.0 ** (-cfg.exact_target_min_decimals)
    candidates = {
        "mean": float(np.mean(x)),
        "sd_sample": float(np.std(x, ddof=1)),
        "sd_population": float(np.std(x, ddof=0)),
    }
    for name, val in candidates.items():
        if not math.isfinite(val) or val == 0:
            continue
        target = _round_sig(val, cfg.exact_target_max_sig_digits)
        if abs(val - target) > tol * max(1.0, abs(target)):
            continue
        if name == "mean":
            # a mean of n values with d decimals has about d + log10(n) decimals; the chance it
            # lands exactly on a value with <= 2 significant digits is roughly 10^(2 - that)
            effective = (
                data_decimals + math.log10(n) + max(0, math.floor(math.log10(abs(target))) + 1)
            )
            chance = min(1.0, 10.0 ** (cfg.exact_target_max_sig_digits - effective))
            if chance > cfg.exact_target_max_chance:
                continue
        else:
            # two-valued or coarse data give exact SDs by construction (20, 30, 20, 30 -> 5.0)
            if len(np.unique(np.round(x, 9))) < 4:
                continue
            effective = 2 * data_decimals + math.log10(n * (n - 1))
            chance = min(1.0, 10.0 ** (cfg.exact_target_max_sig_digits - effective))
            if chance > cfg.exact_target_max_chance:
                continue
        out.append(ExactTarget(v.vid, name, val, target, n, data_decimals, round(chance, 8)))
    return out


# -- standardized sequences -----------------------------------------------------------------


def _is_monotone(values: np.ndarray) -> bool:
    d = np.diff(values)
    return bool(len(d) >= 2 and (np.all(d > 0) or np.all(d < 0)))


def _is_axis_like(values: np.ndarray) -> bool:
    """Monotone and (nearly) evenly spaced: time points, concentrations, displacements."""
    if not _is_monotone(values):
        return False
    d = np.abs(np.diff(values))
    return bool(np.std(d) <= 0.25 * np.mean(d))


def _z_tolerance(v: NumericVector) -> float:
    """Rounding a value to d decimals moves its z-score by at most 0.5 * 10^-d / SD."""
    sd = float(np.std(v.values, ddof=1))
    return 0.5 * 10.0 ** (-v.decimals) / sd if sd > 0 else 0.0


def standardized_matches(
    vectors: list[NumericVector], cfg: RandomnessConfig, exclude: set[tuple[int, int]]
) -> list[StandardizedMatch]:
    """Candidates share length and coarse sorted-z quantiles (also under sign reversal); a
    match must then agree to the combined rounding tolerance, in order (identical / flipped)
    or after sorting (sorted / sorted flipped)."""
    zs: dict[int, np.ndarray] = {}
    groups: dict[tuple, list[tuple[int, int]]] = defaultdict(list)
    for v in vectors:
        x = v.values
        if len(np.unique(np.round(x, 9))) < max(5, 0.5 * len(x)):
            continue  # low-entropy data (thresholds in fixed steps) match by chance
        z = (x - x.mean()) / x.std(ddof=1)
        zs[v.vid] = z
        n = len(z)
        idx = [0, n // 4, n // 2, (3 * n) // 4, n - 1]
        for sign in (+1, -1):
            zsorted = np.sort(sign * z)
            key = (n, *np.round(zsorted[idx], 1).tolist())
            groups[key].append((v.vid, sign))
    by_vid = {v.vid: v for v in vectors}
    matches: list[StandardizedMatch] = []
    done: set[tuple[int, int]] = set()
    for members in groups.values():
        if len(members) < 2:
            continue
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                (va, sa), (vb, sb) = members[i], members[j]
                if va == vb:
                    continue
                pair = (min(va, vb), max(va, vb))
                if pair in done or pair in exclude:
                    continue
                v1, v2 = by_vid[pair[0]], by_vid[pair[1]]
                if len(v1) != len(v2):
                    continue
                if np.allclose(v1.values, v2.values):
                    continue  # a plain copy: the duplication engine reports it
                if _is_axis_like(v1.values) or _is_axis_like(v2.values):
                    continue  # axis or time columns
                if _is_monotone(v1.values) and _is_monotone(v2.values):
                    continue  # two sorted columns with the same shape: not reuse evidence
                sign = sa * sb
                z1, z2 = zs[pair[0]], sign * zs[pair[1]]
                tol = 2.0 * (_z_tolerance(v1) + _z_tolerance(v2)) + 10.0 ** (
                    -cfg.standardized_decimals
                )
                in_order = float(np.max(np.abs(z1 - z2)))
                if in_order <= tol:
                    kind, diff = ("sign_flipped" if sign < 0 else "identical"), in_order
                else:
                    sorted_diff = float(np.max(np.abs(np.sort(z1) - np.sort(z2))))
                    if sorted_diff > tol:
                        continue
                    kind, diff = ("sorted_sign_flipped" if sign < 0 else "sorted"), sorted_diff
                done.add(pair)
                matches.append(
                    StandardizedMatch(
                        pair[0],
                        pair[1],
                        len(v1),
                        kind,
                        float(v1.values.mean()),
                        float(v1.values.std(ddof=1)),
                        float(v2.values.mean()),
                        float(v2.values.std(ddof=1)),
                        diff,
                    )
                )
    return matches


# -- seed recovery --------------------------------------------------------------------------


def _affine_fit(g: np.ndarray, x: np.ndarray) -> tuple[float, float]:
    gm, xm = g.mean(), x.mean()
    var = float(np.sum((g - gm) ** 2))
    if var == 0:
        return 0.0, float(xm)
    a = float(np.sum((g - gm) * (x - xm)) / var)
    return a, float(xm - a * gm)


def _batched_prefix_fit(G: np.ndarray, x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Least-squares x ≈ a*G[i] + b for every row i of G. Returns a, b, max residual per row."""
    gm = G.mean(axis=1, keepdims=True)
    xm = x.mean()
    var = np.sum((G - gm) ** 2, axis=1)
    cov = np.sum((G - gm) * (x - xm), axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        a = np.where(var > 0, cov / var, 0.0)
    b = xm - a * gm[:, 0]
    pred = a[:, None] * G + b[:, None]
    return a, b, np.max(np.abs(pred - x), axis=1)


_PREFIX_CACHE: dict[tuple[str, int, int], np.ndarray] = {}


def prefix_matrix(gen: Generator, n_seeds: int, k: int) -> np.ndarray:
    """First k draws for seeds 0..n_seeds-1, cached: the same matrix serves every vector."""
    key = (gen.name, n_seeds, k)
    cached = _PREFIX_CACHE.get(key)
    if cached is not None:
        return cached
    # reuse a larger cached matrix for the same generator and k
    for (name, n_c, k_c), mat in _PREFIX_CACHE.items():
        if name == gen.name and k_c == k and n_c >= n_seeds:
            return mat[:n_seeds]
    mat = np.vstack(
        [
            _prefix_draws(gen, np.arange(a, min(a + 5000, n_seeds)), k)
            for a in range(0, n_seeds, 5000)
        ]
    )
    _PREFIX_CACHE[key] = mat
    return mat


def _prefix_draws(gen: Generator, seeds: np.ndarray, k: int) -> np.ndarray:
    """k draws for each seed as a (len(seeds), k) matrix, using batch paths where available."""
    if gen.draw.__name__ in ("r_runif", "r_rnorm"):
        keys = r_mt_keys_batch(seeds)
        fn = r_runif_from_key if gen.draw.__name__ == "r_runif" else r_rnorm_from_key
        return np.vstack([fn(keys[i], k) for i in range(len(seeds))])
    return np.vstack([gen.draw(int(s), k) for s in seeds])


def recover_seed(
    v: NumericVector,
    cfg: RandomnessConfig,
    generators: list[Generator] | None = None,
) -> tuple[list[SeedMatch], dict[str, Any]]:
    """Bounded search: seeds 0..seed_search_max-1 for each generator. A prefix of k draws is
    fitted by an affine map; candidates are refitted on every value and must match all of them
    to one unit of the stored precision."""
    generators = generators or GENERATORS
    x = v.values
    n = len(x)
    k = min(cfg.seed_search_prefix, n)
    if v.decimals < 12:
        tol = 10.0 ** (-v.decimals) + 1e-9
    else:
        tol = 1e-9 * max(1.0, float(np.max(np.abs(x))))
    matches: list[SeedMatch] = []
    seeds_total = 0
    inconclusive: list[str] = []
    max_candidates = 50
    for gen in generators:
        G = prefix_matrix(gen, cfg.seed_search_max, k)
        seeds_total += len(G)
        a, b, res = _batched_prefix_fit(G, x[:k])
        candidates = np.nonzero((res <= tol) & (np.abs(a) > 1e-12))[0]
        if len(candidates) > max_candidates:
            inconclusive.append(gen.name)  # too little entropy in the prefix to test this generator
            continue
        for idx in candidates:
            seed = int(idx)
            m = min(n, 40)  # stage 1: a short stretch before drawing the full length
            short = gen.draw(seed, m)
            a_s, b_s = _affine_fit(short, x[:m])
            if float(np.max(np.abs(a_s * short + b_s - x[:m]))) > tol:
                continue
            full = gen.draw(seed, n) if n > m else short
            a_full, b_full = _affine_fit(full, x)
            residual = float(np.max(np.abs(a_full * full + b_full - x)))
            if residual <= tol:
                matches.append(
                    SeedMatch(
                        v.vid,
                        gen.name,
                        gen.family,
                        seed,
                        a_full,
                        b_full,
                        n,
                        k,
                        n - k,
                        residual,
                        tol,
                        cfg.seed_search_max,
                        len(generators),
                    )
                )
    info = {
        "seeds_per_generator": cfg.seed_search_max,
        "generators": [g.name for g in generators],
        "prefix": k,
        "tolerance": tol,
        "seed_hypotheses_tested": seeds_total,
        "inconclusive_generators": inconclusive,
    }
    return matches, info


# -- driver ---------------------------------------------------------------------------------


def run_randomness(
    vectors: list[NumericVector],
    cfg: RandomnessConfig,
    *,
    per_value_decimals: dict[int, list[int]],
    exclude_pairs: set[tuple[int, int]] | None = None,
    derived_vids: set[int] | None = None,
) -> RandomnessOutput:
    exclude_pairs = exclude_pairs or set()
    derived_vids = derived_vids or set()
    out = RandomnessOutput()
    usable = [v for v in vectors if _usable(v, cfg) and v.vid not in derived_vids]
    out.n_vectors = len(usable)
    flagged: set[int] = set()
    for v in usable:
        decs = per_value_decimals.get(v.vid, [v.decimals] * len(v))
        sc = screen_vector(v, cfg, decs)
        if sc.flags:
            out.screens.append(sc)
        hits = exact_targets(v, cfg, int(np.median(decs)) if decs else v.decimals)
        out.exact_targets.extend(hits)
        if hits:
            flagged.add(v.vid)
    out.standardized = standardized_matches(usable, cfg, exclude_pairs)
    for m in out.standardized:
        flagged.update((m.vid1, m.vid2))
    deep = list(usable) if cfg.seed_search_all else [v for v in usable if v.vid in flagged]
    deep = sorted(deep, key=lambda v: -len(v))[: cfg.seed_search_max_vectors]
    deep_vids = {d.vid for d in deep}
    shallow = [v for v in usable if v.vid not in deep_vids and v.decimals >= 1][
        : cfg.seed_search_max_vectors_all
    ]
    shallow_cfg = cfg.model_copy(update={"seed_search_max": cfg.seed_search_max_all})
    info: dict[str, Any] = {}
    for v in deep:
        found, info = recover_seed(v, cfg)
        out.seeds.extend(found)
    for v in shallow:
        found, info_s = recover_seed(v, shallow_cfg)
        out.seeds.extend(found)
        info = info or info_s
    tested = (len(deep) * cfg.seed_search_max + len(shallow) * cfg.seed_search_max_all) * len(
        GENERATORS
    )
    out.seed_search = {
        **info,
        "deep_seeds_per_generator": cfg.seed_search_max,
        "shallow_seeds_per_generator": cfg.seed_search_max_all,
        "vectors_searched_deep": len(deep),
        "vectors_searched_shallow": len(shallow),
        "vectors_flagged": len(flagged),
        "seed_hypotheses_tested": tested,
    }
    return out
