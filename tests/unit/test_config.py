from __future__ import annotations

from pathlib import Path

from scitrace.config import load_settings


def test_defaults_load_from_project_toml() -> None:
    s = load_settings(environ={})
    assert s.duplication.windows == [5, 8, 12]
    assert s.llm.effort_verifier == "high"
    assert s.randomness.seed_search_max == 20_000


def test_user_file_and_env_override(tmp_path: Path) -> None:
    user = tmp_path / "u.toml"
    user.write_text("[duplication]\nmin_sequence_length = 7\n[llm]\nenabled = false\n")
    s = load_settings(user, environ={"SCITRACE_RANDOMNESS__SEED_SEARCH_MAX": "5000"})
    assert s.duplication.min_sequence_length == 7
    assert s.llm.enabled is False
    assert s.randomness.seed_search_max == 5000
    assert s.duplication.windows == [5, 8, 12]
