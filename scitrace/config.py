"""Configuration: defaults in scitrace.toml, overrides from a user file and SCITRACE_* env vars."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "scitrace.toml"


class GeneralConfig(BaseModel):
    audit_dir: str = "audit"
    copy_originals: bool = True


class DuplicationConfig(BaseModel):
    min_sequence_length: int = 5
    windows: list[int] = Field(default_factory=lambda: [5, 8, 12])
    min_reorder_length: int = 6
    affine_r2_threshold: float = 0.999
    exclude_values: list[float] = Field(default_factory=lambda: [0, 1])
    exclude_small_integers_below: int = 10
    rare_min_sig_digits: int = 6
    rare_min_shared: int = 4
    max_chance_runs: float = 0.05
    max_rows_for_row_vectors: int = 500


class RelationshipsConfig(BaseModel):
    holdout_fraction: float = 0.30
    max_coefficient_sig_digits: int = 3


class RandomnessConfig(BaseModel):
    min_vector_length: int = 8
    exact_target_min_decimals: int = 10
    exact_target_max_sig_digits: int = 2
    exact_target_max_chance: float = 0.01
    full_precision_sig_digits: int = 10
    full_precision_fraction: float = 0.5
    standardized_decimals: int = 4
    seed_search_max: int = 20_000  # deep search, flagged vectors
    seed_search_max_all: int = 2_000  # shallow sweep, every usable vector
    seed_search_prefix: int = 6
    seed_search_all: bool = False  # deep search for every vector
    seed_search_max_vectors: int = 20
    seed_search_max_vectors_all: int = 200
    screens_max_code: Literal["F0", "F1", "F2"] = "F1"


class ImagesConfig(BaseModel):
    phash_max_distance: int = 6
    ssim_confirm_threshold: float = 0.90
    sift_min_inliers: int = 15
    sift_min_inlier_ratio: float = 0.30
    geometric_min_ncc: float = 0.70  # appearance agreement after alignment, natural images
    geometric_min_ncc_plot: float = 0.85  # plots and drawings share axes and labels


class CitationsConfig(BaseModel):
    enabled: bool = True
    env_file: str = ".env.scitrace"
    cache_dir: str = "audit/cache"  # HTTP responses, keyed without credentials; shared by bundles
    offline: bool = False  # answer from the cache only; misses are unassessable
    routes: list[str] = ["crossref", "openalex", "pubmed", "europepmc"]
    timeout_s: float = 30
    max_workers: int = 6
    metadata_match_threshold: float = 0.85  # resolved
    plausible_threshold: float = 0.60  # below this on every route: not found (C5)
    year_tolerance: int = 1  # online-first versus print year
    crossref_rps: float = 10
    openalex_rps: float = 10
    ncbi_rps: float = 3
    europepmc_rps: float = 10
    abstract_only_max_code: Literal["C1", "C2"] = "C2"


class ClaimsConfig(BaseModel):
    enabled: bool = True  # needs the LLM gateway; --no-llm reports contexts as C6
    full_text: bool = True  # fetch Europe PMC full text / open-access PDFs, else abstracts only
    max_contexts: int | None = None  # cap for cost control; None = every citation context
    batch_size: int = 8  # citation sentences per claim-splitting call
    max_passages: int = 20  # paragraphs of the source shown to the judge
    passage_chars: int = 1500
    max_workers: int = 4
    source_timeout_s: float = 60


class AgentsConfig(BaseModel):
    mapper: bool = True  # light evidence map (captions to sheets, declared controls)
    interpreter: bool = True  # prose for reportable findings; numbers guarded
    interpreter_batch: int = 5
    verifier: bool = True  # challenge discrepancies with read-only tools
    verifier_statuses: list[str] = ["discrepancy"]
    verifier_min_severity: Literal["informational", "minor", "moderate", "major", "critical"] = (
        "minor"
    )
    verifier_max_turns: int = 6
    max_findings_per_stage: int | None = None  # cost cap for interpreter and verifier


Effort = Literal["low", "medium", "high", "xhigh", "max"]


class LLMConfig(BaseModel):
    enabled: bool = True
    env_file: str = ".env.claude"
    protocol: Literal["auto", "anthropic", "openai"] = "auto"
    max_tokens: int = 16000
    timeout_s: float = 600
    effort_mapper: Effort = "medium"
    effort_interpreter: Effort = "medium"
    effort_verifier: Effort = "high"
    effort_judge: Effort = "high"


class Settings(BaseModel):
    general: GeneralConfig = Field(default_factory=GeneralConfig)
    duplication: DuplicationConfig = Field(default_factory=DuplicationConfig)
    relationships: RelationshipsConfig = Field(default_factory=RelationshipsConfig)
    randomness: RandomnessConfig = Field(default_factory=RandomnessConfig)
    images: ImagesConfig = Field(default_factory=ImagesConfig)
    citations: CitationsConfig = Field(default_factory=CitationsConfig)
    claims: ClaimsConfig = Field(default_factory=ClaimsConfig)
    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)


def _deep_update(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_update(out[key], value)
        else:
            out[key] = value
    return out


def _env_overrides(environ: dict[str, str]) -> dict[str, Any]:
    """SCITRACE_<SECTION>__<KEY>=value, e.g. SCITRACE_LLM__ENABLED=false."""
    out: dict[str, Any] = {}
    for name, raw in environ.items():
        if not name.startswith("SCITRACE_") or "__" not in name:
            continue
        section, key = name[len("SCITRACE_") :].lower().split("__", 1)
        value: Any = raw
        low = raw.lower()
        if low in {"true", "false"}:
            value = low == "true"
        else:
            try:
                value = int(raw)
            except ValueError:
                try:
                    value = float(raw)
                except ValueError:
                    pass
        out.setdefault(section, {})[key] = value
    return out


def load_settings(
    config_path: Path | str | None = None, environ: dict[str, str] | None = None
) -> Settings:
    """Defaults from scitrace.toml, then an optional user file, then env vars."""
    data: dict[str, Any] = {}
    if DEFAULT_CONFIG_PATH.exists():
        data = tomllib.loads(DEFAULT_CONFIG_PATH.read_text())
    if config_path is not None:
        user = tomllib.loads(Path(config_path).read_text())
        data = _deep_update(data, user)
    data = _deep_update(data, _env_overrides(environ if environ is not None else dict(os.environ)))
    return Settings.model_validate(data)
