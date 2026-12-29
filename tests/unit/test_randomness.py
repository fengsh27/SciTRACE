from __future__ import annotations

import numpy as np
import pytest

from scitrace.config import RandomnessConfig
from scitrace.engines import rng_generators as G
from scitrace.engines.randomness import (
    exact_targets,
    recover_seed,
    run_randomness,
    screen_vector,
    standardized_matches,
)
from scitrace.engines.vectors import NumericVector

CFG = RandomnessConfig(seed_search_max=3000)


def vec(vid: int, values, decimals: int = 3, label: str = "x") -> NumericVector:
    return NumericVector(
        vid=vid,
        file="f.xlsx",
        sheet="S",
        block_id="f.xlsx::S::B2:D40",
        orientation="col",
        index=1 + vid,
        positions=tuple(range(2, 2 + len(values))),
        values=np.asarray(values, float),
        decimals=decimals,
        label=label,
    )


# R reference values (set.seed(s); runif(3) / rnorm(3)), 7 significant digits as printed by R.
R_RUNIF = {
    42: [0.9148060, 0.9370754, 0.2861395],
    123: [0.2875775, 0.7883051, 0.4089769],
    1: [0.2655087, 0.3721239, 0.5728534],
}
R_RNORM = {
    42: [1.3709584, -0.5646982, 0.3631284],
    123: [-0.5604756, -0.2301775, 1.5587083],
    1: [-0.6264538, 0.1836433, -0.8356286],
}


@pytest.mark.parametrize("seed", [42, 123, 1])
def test_r_generators_match_reference(seed: int) -> None:
    assert np.allclose(G.r_runif(seed, 3), R_RUNIF[seed], atol=5e-8)
    assert np.allclose(G.r_rnorm(seed, 3), R_RNORM[seed], atol=5e-8)
    keys = G.r_mt_keys_batch(np.array([seed, seed + 1]))
    assert np.array_equal(keys[0], G.r_mt_key(seed)) and np.array_equal(
        keys[1], G.r_mt_key(seed + 1)
    )


def test_python_and_numpy_generators_are_exact() -> None:
    import random

    r = random.Random(5)
    assert G.py_random(5, 3).tolist() == [r.random() for _ in range(3)]
    assert np.array_equal(G.np_legacy_random(5, 3), np.random.RandomState(5).random_sample(3))
    assert np.array_equal(G.np_pcg64_normal(5, 3), np.random.default_rng(5).standard_normal(3))


@pytest.mark.parametrize(
    "gen_name,draw",
    [
        ("NumPy RandomState.standard_normal (MT19937)", G.np_legacy_normal),
        ("R Mersenne-Twister rnorm (inversion)", G.r_rnorm),
        ("Python random.gauss", G.py_gauss),
    ],
)
def test_seed_recovery_finds_the_seed(gen_name: str, draw) -> None:
    seed = 777
    x = np.round(20 + 4 * draw(seed, 15), 3)
    found, info = recover_seed(vec(1, x), CFG)
    hits = [(m.generator, m.seed) for m in found]
    assert (gen_name, seed) in hits, (hits, info)
    m = next(m for m in found if m.generator == gen_name)
    assert abs(m.a - 4) < 1e-3 and abs(m.b - 20) < 1e-2 and m.max_residual <= m.tolerance
    assert info["seed_hypotheses_tested"] == 3000 * len(G.GENERATORS)


def test_seed_recovery_negative_on_measurement_like_data() -> None:
    x = np.round(
        np.random.default_rng(99).normal(20, 4, 15) + np.random.default_rng(7).normal(0, 0.3, 15), 2
    )
    found, _ = recover_seed(vec(1, x, 2), RandomnessConfig(seed_search_max=500))
    assert found == []


def test_exact_targets() -> None:
    z = np.random.RandomState(1).normal(size=10)
    z = 0.055 * (z - z.mean()) / z.std(ddof=1) + 0.77
    hits = exact_targets(vec(1, z, 15), CFG, 15)
    assert {(h.statistic, h.target) for h in hits} >= {("mean", 0.77), ("sd_sample", 0.055)}
    clean = np.round(np.random.RandomState(2).normal(10, 2, 30), 2)
    assert exact_targets(vec(2, clean, 2), CFG, 2) == []
    coarse = np.array([0.75, 0.79] * 5)  # mean exactly 0.77 by construction of coarse data
    assert exact_targets(vec(3, coarse, 2), CFG, 2) == []  # chance too high to report


def test_screens_quiet_on_rounded_normal_data() -> None:
    clean = np.round(np.random.RandomState(2).normal(10, 2, 30), 2)
    s = screen_vector(vec(1, clean, 2), CFG, [2] * 30)
    assert s.flags == [] and s.best_family in ("normal", "lognormal", "gamma")
    full = np.random.RandomState(3).normal(10, 2, 30)
    s2 = screen_vector(vec(2, full, 15), CFG, [15] * 30)
    assert "full_precision_values" in s2.flags


def test_standardized_reuse_sorted_and_flipped() -> None:
    base = np.round(np.random.RandomState(3).normal(50, 5, 12), 2)
    z = (base - base.mean()) / base.std(ddof=1)
    reuse_sorted = np.round(np.sort(100 + 3 * z), 3)
    flipped = np.round(7 - 2 * z, 3)
    other = np.round(np.random.RandomState(4).normal(50, 5, 12), 2)
    ms = standardized_matches(
        [vec(1, base, 2), vec(2, reuse_sorted, 3), vec(3, flipped, 3), vec(4, other, 2)], CFG, set()
    )
    kinds = {(m.vid1, m.vid2): m.kind for m in ms}
    assert kinds[(1, 2)] == "sorted"
    assert kinds[(1, 3)] == "sign_flipped"
    assert all(4 not in pair for pair in kinds)


def test_run_randomness_flags_and_searches_only_flagged() -> None:
    z = np.random.RandomState(1).normal(size=12)
    target = 0.055 * (z - z.mean()) / z.std(ddof=1) + 0.77
    clean = np.round(np.random.RandomState(2).normal(10, 2, 12), 2)
    vectors = [vec(1, target, 15), vec(2, clean, 2)]
    out = run_randomness(
        vectors,
        RandomnessConfig(seed_search_max=200, seed_search_max_all=50),
        per_value_decimals={1: [15] * 12, 2: [2] * 12},
    )
    assert out.n_vectors == 2
    assert {e.vid for e in out.exact_targets} == {1}
    assert out.seed_search["vectors_searched_deep"] == 1
    assert out.seed_search["vectors_searched_shallow"] == 1
    assert out.seed_search["vectors_flagged"] == 1
