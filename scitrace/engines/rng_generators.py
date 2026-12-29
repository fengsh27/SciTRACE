"""Random number generators reimplemented or wrapped for seed recovery (plan 4.3).

Each generator takes an integer seed and returns ``n`` draws exactly as the original software
would. Supported: Python ``random`` (Mersenne Twister, 53-bit doubles), NumPy legacy
``RandomState`` (MT19937), NumPy ``default_rng`` (PCG64), and R's default Mersenne-Twister with
``set.seed`` scrambling, ``runif`` (one 32-bit word per draw) and ``rnorm`` by inversion.

R's generator is reimplemented in Python/NumPy: the ``set.seed`` scrambling (50 LCG steps), one
LCG word for the position slot, and the 624-word state (624 more LCG steps) are computed
directly; the raw 32-bit Mersenne Twister words are then drawn through NumPy's MT19937, whose
core is the same algorithm.
Reference values from R itself are in the test-suite; regenerate them with R when possible.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from scipy.stats import norm

R_BIG = 134217728.0  # 2^27, used by R's rnorm inversion
I2_32M1 = 2.328306437080797e-10  # R's constant 1/(2^32 - 1)


@dataclass(frozen=True)
class Generator:
    name: str
    family: str  # uniform | normal
    draw: Callable[[int, int], np.ndarray]


# -- R Mersenne-Twister -------------------------------------------------------------------


def r_initial_scrambling(seed: int) -> int:
    seed &= 0xFFFFFFFF
    for _ in range(50):
        seed = (69069 * seed + 1) & 0xFFFFFFFF
    return seed


def r_mt_key(seed: int) -> np.ndarray:
    """The 624 uint32 words R loads into the MT state for ``set.seed(seed)``."""
    s = r_initial_scrambling(seed)
    s = (69069 * s + 1) & 0xFFFFFFFF  # first word goes to dummy[0] (mti), then overwritten
    key = np.empty(624, dtype=np.uint32)
    for j in range(624):
        s = (69069 * s + 1) & 0xFFFFFFFF
        key[j] = s
    return key


def r_mt_keys_batch(seeds: np.ndarray) -> np.ndarray:
    """Vectorised ``r_mt_key`` for many seeds at once: shape (len(seeds), 624)."""
    s = seeds.astype(np.uint64) & np.uint64(0xFFFFFFFF)
    for _ in range(50):
        s = (np.uint64(69069) * s + np.uint64(1)) & np.uint64(0xFFFFFFFF)
    s = (np.uint64(69069) * s + np.uint64(1)) & np.uint64(0xFFFFFFFF)  # dummy[0] word
    keys = np.empty((len(seeds), 624), dtype=np.uint32)
    for j in range(624):
        s = (np.uint64(69069) * s + np.uint64(1)) & np.uint64(0xFFFFFFFF)
        keys[:, j] = s.astype(np.uint32)
    return keys


def _r_words_from_key(key: np.ndarray, n: int) -> np.ndarray:
    rs = np.random.RandomState()
    rs.set_state(("MT19937", key, 624, 0, 0.0))
    raw = rs.bytes(4 * n)
    return np.frombuffer(raw, dtype="<u4").astype(np.float64)


def _r_fixup(u: np.ndarray) -> np.ndarray:
    u = u.copy()
    u[u <= 0.0] = 0.5 * I2_32M1
    u[1.0 - u <= 0.0] = 1.0 - 0.5 * I2_32M1
    return u


def r_runif_from_key(key: np.ndarray, n: int) -> np.ndarray:
    words = _r_words_from_key(key, n)
    return _r_fixup(words * 2.3283064365386963e-10)


def r_runif(seed: int, n: int) -> np.ndarray:
    """R: set.seed(seed); runif(n)  (default Mersenne-Twister, Inversion)."""
    return r_runif_from_key(r_mt_key(seed), n)


def r_rnorm_from_key(key: np.ndarray, n: int) -> np.ndarray:
    words = _r_words_from_key(key, 2 * n)
    u = _r_fixup(words * 2.3283064365386963e-10)
    u1, u2 = u[0::2], u[1::2]
    big = np.floor(R_BIG * u1) + u2
    return norm.ppf(big / R_BIG)


def r_rnorm(seed: int, n: int) -> np.ndarray:
    """R: set.seed(seed); rnorm(n)  (inversion with 2^27 refinement, two uniforms per draw)."""
    return r_rnorm_from_key(r_mt_key(seed), n)


# -- Python random --------------------------------------------------------------------------


def py_random(seed: int, n: int) -> np.ndarray:
    rng = random.Random(seed)
    return np.array([rng.random() for _ in range(n)])


def py_gauss(seed: int, n: int) -> np.ndarray:
    rng = random.Random(seed)
    return np.array([rng.gauss(0.0, 1.0) for _ in range(n)])


def py_normalvariate(seed: int, n: int) -> np.ndarray:
    rng = random.Random(seed)
    return np.array([rng.normalvariate(0.0, 1.0) for _ in range(n)])


# -- NumPy ----------------------------------------------------------------------------------


def np_legacy_random(seed: int, n: int) -> np.ndarray:
    return np.random.RandomState(seed).random_sample(n)


def np_legacy_normal(seed: int, n: int) -> np.ndarray:
    return np.random.RandomState(seed).standard_normal(n)


def np_pcg64_random(seed: int, n: int) -> np.ndarray:
    return np.random.default_rng(seed).random(n)


def np_pcg64_normal(seed: int, n: int) -> np.ndarray:
    return np.random.default_rng(seed).standard_normal(n)


GENERATORS: list[Generator] = [
    Generator("R Mersenne-Twister runif", "uniform", r_runif),
    Generator("R Mersenne-Twister rnorm (inversion)", "normal", r_rnorm),
    Generator("Python random.random", "uniform", py_random),
    Generator("Python random.gauss", "normal", py_gauss),
    Generator("Python random.normalvariate", "normal", py_normalvariate),
    Generator("NumPy RandomState.random_sample (MT19937)", "uniform", np_legacy_random),
    Generator("NumPy RandomState.standard_normal (MT19937)", "normal", np_legacy_normal),
    Generator("NumPy default_rng.random (PCG64)", "uniform", np_pcg64_random),
    Generator("NumPy default_rng.standard_normal (PCG64)", "normal", np_pcg64_normal),
]
