"""LLM wrapper tests against a fake gateway (httpx MockTransport). No network, no key."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from scitrace.config import LLMConfig
from scitrace.llm import (
    GatewayConfig,
    LLMClient,
    LLMError,
    LLMUnavailable,
    extract_json,
    probe_gateway,
)

CFG = GatewayConfig(
    base_url="https://gw.example/v1", api_key="sk-secret-123", model="claude-opus-5"
)


class Answer(BaseModel):
    verdict: str
    n: int


def _openai_only(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={"data": [{"id": "claude-opus-5"}]})
    if request.url.path.endswith("/messages"):
        return httpx.Response(404, json={"error": {"message": "not found"}})
    if request.url.path.endswith("/chat/completions"):
        body = json.loads(request.content)
        if "response_format" in body and body["response_format"]["type"] == "json_schema":
            return httpx.Response(400, json={"error": {"message": "response_format unsupported"}})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '```json\n{"verdict": "ok", "n": 3}\n```'},
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )
    return httpx.Response(500)


def test_probe_detects_openai_only_gateway() -> None:
    result = probe_gateway(CFG, transport=httpx.MockTransport(_openai_only))
    assert result.reachable
    assert result.models == ["claude-opus-5"]
    assert result.anthropic_messages is False
    assert result.openai_chat is True
    assert result.protocol == "openai"
    assert "sk-secret-123" not in json.dumps(result.__dict__)


def test_probe_handles_503() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": {"message": "auth db unreachable"}})

    result = probe_gateway(CFG, transport=httpx.MockTransport(down))
    assert result.reachable is False
    assert result.protocol is None
    assert result.models_status == 503


def test_openai_path_falls_back_from_json_schema_and_logs(tmp_path: Path) -> None:
    log = tmp_path / "llm.jsonl"
    client = LLMClient(
        CFG, LLMConfig(), protocol=None, log_path=log, transport=httpx.MockTransport(_openai_only)
    )
    assert client.protocol == "openai"
    out = client.complete_structured(stage="test", system="s", user="u", schema=Answer)
    assert out == Answer(verdict="ok", n=3)
    assert client.native_structured_outputs is False
    rec = json.loads(log.read_text().splitlines()[-1])
    assert rec["input_tokens"] == 10 and rec["ok"] is True and rec["protocol"] == "openai"
    assert "sk-secret-123" not in log.read_text()


def test_retry_feeds_back_validation_error_then_fails() -> None:
    calls: list[str] = []

    def bad(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body["messages"][-1]["content"])
        return httpx.Response(
            200,
            json={"choices": [{"finish_reason": "stop", "message": {"content": '{"verdict": 1}'}}]},
        )

    client = LLMClient(CFG, LLMConfig(protocol="openai"), transport=httpx.MockTransport(bad))
    with pytest.raises(LLMError):
        client.complete_structured(stage="t", system="s", user="u", schema=Answer)
    assert len(calls) == 2
    assert "did not validate" in calls[1]


@pytest.mark.gateway_config
def test_from_env_reads_file_and_never_exposes_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("CATION_BASE_URL", "CATION_API_KEY", "CATION_MODEL", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env.claude"
    env.write_text("CATION_BASE_URL=https://g.example/v1/\nCATION_API_KEY=abc\nCATION_MODEL=m\n")
    cfg = GatewayConfig.from_env(env)
    assert cfg.base_url == "https://g.example/v1"
    assert cfg.redacted()["api_key"] == "***"
    with pytest.raises(LLMUnavailable):
        GatewayConfig.from_env(tmp_path / "missing.env")


def test_anthropic_base_url_drops_v1_suffix() -> None:
    assert CFG.anthropic_base_url == "https://gw.example/v1"[:-3]
    plain = GatewayConfig(base_url="https://gw.example", api_key="k", model="m")
    assert plain.anthropic_base_url == "https://gw.example"


def test_extract_json_variants() -> None:
    assert extract_json('here: {"a": 1} thanks') == '{"a": 1}'
    assert extract_json('```json\n{"a": 1}\n```') == '{"a": 1}'
